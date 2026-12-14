// Copyright (c) 2026 Kenneth Stott
// Canary: 7be0a4f1-52c8-4d3e-9b17-e8d06c2a95f3
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1616, REQ-1348, REQ-1289: an org's address and the control plane's, as two real browser
// origins. An invitation link names the org; it is redeemed on the control plane, whose storage and
// session the org's address cannot read. With a session already held there the invitation was lost
// between the two, and the account was sent to sign in again without end (cloud.provisa.dev,
// 2026-12-13). The hosts are mapped as in auth-relay.spec.ts; the server's answers are stubbed by
// host, as the middleware decides them: an org refuses every request of an account not its member.
// REQ-2006: the deployment's public invite opens a visitor's sandbox instead, with no account.

import type { Page, Route } from "@playwright/test";
import { expect, test } from "./coverage";

const UI_PORT = process.env.PROVISA_E2E_UI_PORT ?? "3901";
const CONTROL_PLANE = `http://cloud.provisa.test:${UI_PORT}`;
const ORG = `http://sandbox.provisa.test:${UI_PORT}`;
const INVITE = "d3011ee8-01db-408c-ac79-10226898b649";
const PUBLIC_INVITE = "eca0374b-fce8-45bd-8347-5f9d6e7931c3";
const VISITOR_ORG = "sbx0123456789ab";
const VISITOR_TOKEN = "provisa_pat_visitor";

test.use({
  launchOptions: {
    args: ["--host-resolver-rules=MAP *.provisa.test 127.0.0.1"],
  },
  // The org's refusal of an account that is not its member is the case under test.
  allowedBrowserErrors: ["status of 401", "status of 403", "Failed to load resource"],
});

/** A deployment on provisa.test with one account, signed in on the control plane only (or not). */
async function deployment(page: Page, opts: { memberOf: string[]; signedIn?: boolean }) {
  const memberOf = [...opts.memberOf];
  const redeemedOn: string[] = [];
  // Each sandbox opened: the bearer its request carried, if any.
  const opened: (string | undefined)[] = [];

  await page.route("**/deployment-config.js", (route: Route) =>
    route.fulfill({
      body: 'window.__PROVISA_ORG_BASE_DOMAIN__ = "provisa.test";',
      contentType: "application/javascript",
    }),
  );
  await page.route("**/firebase-config.js", (route: Route) =>
    route.fulfill({ body: "", contentType: "application/javascript" }),
  );
  await page.route("**/setup/status", (route: Route) =>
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
  await page.route("**/auth/bootstrap-status", (route: Route) =>
    route.fulfill({ json: { unclaimed: false } }),
  );
  await page.route("**/orgs/branding", (route: Route) =>
    route.fulfill({ json: { org_id: "sandbox", name: "Sandbox", branding: {}, logo: false } }),
  );
  await page.route("**/public/invite-info/*", (route: Route) => {
    const token = new URL(route.request().url()).pathname.split("/").at(-1);
    return route.fulfill({
      json: {
        token,
        org_id: "sandbox",
        org_name: "Sandbox",
        role_id: "sandbox",
        valid: true,
        demo: token === PUBLIC_INVITE ? "starthere" : null,
      },
    });
  });
  await page.route("**/public/demos/starthere?*", (route: Route) => {
    opened.push(route.request().headers()["authorization"]);
    return route.fulfill({
      json: { org_id: VISITOR_ORG, demo: "starthere", token: VISITOR_TOKEN },
    });
  });
  await page.route("**/public/sandboxes/*", (route: Route) =>
    route.fulfill({ json: { demo: "starthere", ended: false } }),
  );
  await page.route("**/auth/me", (route: Route) => {
    const bearer = route.request().headers()["authorization"];
    if (!bearer) {
      return route.fulfill({ status: 401, json: { detail: "Authentication required" } });
    }
    if (new URL(route.request().url()).hostname.startsWith(VISITOR_ORG)) {
      if (bearer !== `Bearer ${VISITOR_TOKEN}`) {
        return route.fulfill({ status: 403, json: { detail: "Not the sandbox's visitor" } });
      }
      return route.fulfill({
        json: {
          user_id: `sandbox-visitor-${VISITOR_ORG}`,
          email: null,
          display_name: "Demo visitor",
          given_name: null,
          family_name: null,
          dev_mode: false,
          billing: false,
          active_org_id: VISITOR_ORG,
          control_plane_id: "e2e-control-plane",
          org_memberships: [{ org_id: VISITOR_ORG, org_name: "Start here sandbox" }],
          assignments: [{ role_id: "sandbox", domain_id: "*" }],
          env_capabilities: [],
          derived_roles: [],
        },
      });
    }
    const onOrg = new URL(route.request().url()).hostname.startsWith("sandbox.");
    if (onOrg && !memberOf.includes("sandbox")) {
      return route.fulfill({ status: 403, json: { detail: "Not a member of org 'sandbox'" } });
    }
    return route.fulfill({
      json: {
        user_id: "kim",
        email: "kim@example.com",
        display_name: "Kim",
        given_name: null,
        family_name: null,
        dev_mode: false,
        billing: false,
        active_org_id: onOrg ? "sandbox" : null,
        control_plane_id: "e2e-control-plane",
        org_memberships: memberOf.map((id) => ({ org_id: id, org_name: id })),
        assignments: [{ role_id: "org_admin", domain_id: "*" }],
        env_capabilities: [],
        derived_roles: [],
      },
    });
  });
  await page.route("**/auth/redeem-invite", (route: Route) => {
    redeemedOn.push(new URL(route.request().url()).hostname);
    memberOf.push("sandbox");
    return route.fulfill({
      json: { user_id: "kim", org_id: "sandbox", role_id: "sandbox_user" },
    });
  });
  await page.route("**/admin/graphql", (route: Route) => {
    const op = (route.request().postDataJSON() as { operationName?: string } | null)?.operationName;
    if (op === "RegionChoices")
      return route.fulfill({ json: { data: { regionChoices: { regions: [], connected: null } } } });
    return route.fulfill({ json: { data: { roles: [], domains: [] } } });
  });

  // What a completed sign-in leaves, on the control plane's origin and no other.
  await page.goto(`${CONTROL_PLANE}/auth-relay.html`);
  if (opts.signedIn !== false)
    await page.evaluate(() => localStorage.setItem("provisa_token", "tok-kim"));
  return { redeemedOn, opened };
}

test("an invitation to an org is redeemed for the account already signed in", async ({ page }) => {
  const { redeemedOn } = await deployment(page, { memberOf: ["acme"] });

  await page.goto(`${ORG}/register?invite=${INVITE}`);

  // Through the control plane and back: the org's address opens the app for its new member.
  await expect.poll(() => redeemedOn, { timeout: 60000 }).toEqual(["cloud.provisa.test"]);
  await page.waitForURL((url) => url.origin === ORG && url.pathname !== "/register", {
    timeout: 60000,
  });
  expect(page.url()).not.toContain("invite=");
  expect(await page.evaluate(() => localStorage.getItem("provisa_token"))).toBe("tok-kim");
  await expect(page.getByTestId("arrival-account")).toHaveCount(0);
});

test("an account that is not a member is told so once, still signed in", async ({ page }) => {
  const { redeemedOn } = await deployment(page, { memberOf: ["acme"] });

  await page.goto(`${ORG}/query`);

  await expect(page.getByTestId("arrival-account")).toContainText("kim@example.com", {
    timeout: 60000,
  });
  await expect(page.getByRole("heading", { name: /not a member of sandbox/ })).toBeVisible();
  await expect(page.getByTestId("arrival-own-org")).toBeVisible();
  await expect(page.getByTestId("arrival-other-account")).toBeVisible();
  expect(new URL(page.url()).origin).toBe(CONTROL_PLANE);
  expect(await page.evaluate(() => localStorage.getItem("provisa_token"))).toBe("tok-kim");
  expect(redeemedOn).toEqual([]);
});

for (const { who, memberOf, signedIn, login } of [
  { who: "nobody signed in", memberOf: [], signedIn: false, login: null },
  {
    who: "an account outside the sandbox org",
    memberOf: ["acme"],
    signedIn: true,
    login: "tok-kim",
  },
  { who: "a member of the sandbox org", memberOf: ["sandbox"], signedIn: true, login: "tok-kim" },
]) {
  test(`the public invite opens a sandbox with no account: ${who}`, async ({ page }) => {
    const { redeemedOn, opened } = await deployment(page, { memberOf, signedIn });
    const visited: string[] = [];
    page.on("framenavigated", (frame) => {
      if (frame === page.mainFrame()) visited.push(new URL(frame.url()).pathname);
    });

    await page.goto(`${ORG}/register?invite=${PUBLIC_INVITE}`);

    // On the sandbox's own address, at the page a source is connected on, as its visitor.
    await page.waitForURL(
      (url) => url.hostname === `${VISITOR_ORG}.provisa.test` && url.pathname === "/sources",
      { timeout: 60000 },
    );
    expect(page.url()).not.toContain("provisa_sandbox");
    expect(opened).toEqual([undefined]);
    expect(redeemedOn).toEqual([]);
    expect(visited).not.toContain("/login");

    // The login the browser held is as it was, and nothing is left for it to redeem.
    await page.goto(`${CONTROL_PLANE}/auth-relay.html`);
    const held = await page.evaluate(() => [
      localStorage.getItem("provisa_token"),
      localStorage.getItem("provisa_pending_invite"),
    ]);
    expect(held).toEqual([login, null]);
  });
}
