// Copyright (c) 2026 Kenneth Stott
// Canary: 586296f7-c3b2-48ef-a0c7-42580e6515fb
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2006 (amended 2026-12-13): a live demo's visitor is never sent to the sign-in page. A visit
// lives in one tab's session storage, which only a browser keeps apart from another tab's of the same
// address: the sandbox's address opened in a new tab went to the control plane's sign-in. The hosts
// are mapped as in auth-relay.spec.ts, and the server's answers are stubbed by host.

import type { BrowserContext, Route } from "@playwright/test";
import { expect, test } from "./coverage";

const UI_PORT = process.env.PROVISA_E2E_UI_PORT ?? "3901";
const CONTROL_PLANE = `http://cloud.provisa.test:${UI_PORT}`;
const SANDBOXES = ["sbx0123456789ab", "sbxba9876543210"];
const address = (org: string) => `http://${org}.provisa.test:${UI_PORT}`;

test.use({
  launchOptions: { args: ["--host-resolver-rules=MAP *.provisa.test 127.0.0.1"] },
  // A sandbox that has ended refuses its visitor's token: the case under test.
  allowedBrowserErrors: ["status of 401", "status of 404", "Failed to load resource"],
});

/** A deployment on provisa.test whose retail demo opens each of SANDBOXES in turn, with a Provisa
 * login held on the control plane. `ended` is the sandboxes since deleted. */
async function deployment(context: BrowserContext) {
  const ended = new Set<string>();
  const bearers: (string | undefined)[] = [];
  let opened = 0;
  const hostOf = (route: Route) => new URL(route.request().url()).hostname.split(".")[0];

  await context.route("**/deployment-config.js", (route) =>
    route.fulfill({
      body: 'window.__PROVISA_ORG_BASE_DOMAIN__ = "provisa.test";',
      contentType: "application/javascript",
    }),
  );
  await context.route("**/firebase-config.js", (route) =>
    route.fulfill({ body: "", contentType: "application/javascript" }),
  );
  await context.route("**/setup/status", (route) =>
    route.fulfill({
      json: {
        needs_setup: false,
        demo_mode: false,
        auth_enabled: true,
        multitenancy: true,
        example_queries: [],
        named_demo: null,
        demo_tour: [],
      },
    }),
  );
  await context.route("**/public/demos/retail?*", (route) => {
    const org = SANDBOXES[opened];
    opened += 1;
    return route.fulfill({ json: { org_id: org, demo: "retail", token: `pat-${org}` } });
  });
  await context.route("**/public/sandboxes/*", (route) => {
    const org = new URL(route.request().url()).pathname.split("/").at(-1)!;
    return route.fulfill({ json: { demo: "retail", ended: ended.has(org) } });
  });
  await context.route("**/sandboxes/closing", (route) => route.fulfill({ status: 204 }));
  await context.route("**/auth/me", (route) => {
    const org = hostOf(route);
    const bearer = route.request().headers()["authorization"];
    bearers.push(bearer);
    if (ended.has(org) || bearer !== `Bearer pat-${org}`) {
      return route.fulfill({ status: 401, json: { detail: "Authentication required" } });
    }
    return route.fulfill({
      json: {
        user_id: `sandbox-visitor-${org}`,
        email: null,
        display_name: "Demo visitor",
        given_name: null,
        family_name: null,
        dev_mode: false,
        billing: false,
        active_org_id: org,
        control_plane_id: "e2e-control-plane",
        org_memberships: [{ org_id: org, org_name: "Retail sandbox" }],
        assignments: [{ role_id: "sandbox", domain_id: "*" }],
        env_capabilities: [],
        derived_roles: [],
      },
    });
  });
  // Each admin operation the sandbox's pages ask is answered with its own fields (an empty
  // model); one not listed here is recorded, and the test fails naming it.
  const unanswered: string[] = [];
  await context.route("**/admin/graphql", (route) => {
    const op = (route.request().postDataJSON() as { operationName?: string }).operationName ?? "";
    const data = ADMIN_ANSWERS[op];
    if (data === undefined) {
      unanswered.push(op);
      return route.fulfill({ json: { errors: [{ message: `no stub for ${op}` }] } });
    }
    return route.fulfill({ json: { data } });
  });
  return { ended, bearers, unanswered };
}

/** The admin operations a sandbox visitor's pages ask, by operationName, each with its own fields
 * (provisa-ui/src/hooks/admin.graphql): an empty model, and no region declared. */
const ADMIN_ANSWERS: Record<string, Record<string, unknown>> = {
  RolesQuery: { roles: [] },
  DomainsQuery: { domains: [] },
  SourcesQuery: { sources: [] },
  TablesQuery: { tables: [] },
  TableListQuery: { tables: [] },
  TableRowsQuery: { tables: [] },
  RelationshipsQuery: { relationships: [] },
  RLSRulesQuery: { rlsRules: [] },
  RegionChoices: { regionChoices: { regions: [], connected: null } },
};

test("a demo sandbox opened in another tab, or ended, offers the demo again and no sign-in", async ({
  page,
  context,
}) => {
  const { ended, bearers, unanswered } = await deployment(context);
  await page.goto(`${CONTROL_PLANE}/auth-relay.html`);
  await page.evaluate(() => localStorage.setItem("provisa_token", "tok-kim"));

  await page.goto(`${CONTROL_PLANE}/demos/retail`);
  await page.waitForURL((url) => url.origin === address(SANDBOXES[0]), { timeout: 60000 });
  await expect.poll(() => bearers, { timeout: 60000 }).toContain(`Bearer pat-${SANDBOXES[0]}`);
  await expect(page.getByTestId("sandbox-over")).toHaveCount(0);

  // The sandbox's own address, in a new tab.
  const other = await context.newPage();
  await other.goto(`${address(SANDBOXES[0])}/`);
  await expect(other.getByTestId("sandbox-over")).toBeVisible({ timeout: 60000 });
  expect(new URL(other.url()).origin).toBe(address(SANDBOXES[0]));
  await other.close();

  // The visit's own tab, once its sandbox has ended.
  ended.add(SANDBOXES[0]);
  await page.reload();
  await page.getByTestId("sandbox-over-open").click({ timeout: 60000 });
  await page.waitForURL((url) => url.origin === address(SANDBOXES[1]), { timeout: 60000 });
  await expect.poll(() => bearers, { timeout: 60000 }).toContain(`Bearer pat-${SANDBOXES[1]}`);

  // The login the browser held was neither used nor ended.
  expect(bearers).not.toContain("Bearer tok-kim");
  await page.goto(`${CONTROL_PLANE}/auth-relay.html`);
  expect(await page.evaluate(() => localStorage.getItem("provisa_token"))).toBe("tok-kim");
  expect(unanswered, "admin operations with no stubbed answer").toEqual([]);
});
