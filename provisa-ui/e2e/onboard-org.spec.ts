// Copyright (c) 2026 Kenneth Stott
// Canary: 9d4f1b8a-6e27-4c30-b95a-1f8e0c3a7d62
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import type { Route } from "@playwright/test";
import { Kind, parse } from "graphql";
import { test, expect } from "./coverage";

/**
 * REQ-1266: a member-less authenticated user is routed to self-service org creation, fills the
 * form (with demo data), sees "provisioning…" while the create+poll runs, and on ready the app
 * binds the new org and navigates into the shell, on the new org's welcome (REQ-1276). Backend
 * routes are stubbed so this isolates the UI onboarding contract (create body carries
 * include_demo, poll drives ready, org is bound); the full two-org data plane is covered by backend
 * integration tests.
 */

const ORG_ID = "carolco";

/** Root fields whose value is an object, not a list. Every other root field the shell reads
 * (roles, domains, sources, tables, relationships) is a list, answered empty. */
const OBJECT_ROOTS: Record<string, unknown> = {
  regionChoices: { regions: [], connected: null }, // REQ-1921: no regions declared
};

/** The shell's GraphQL reads (AuthProvider bootstrap, the admin rail's RegionChoices, useOrgHas and
 * the tour prefetch: Sources/Tables/TableRows/Relationships queries), each answered empty with every
 * root field its own document selects. A read answered without a field it asked for is an uncaught
 * Apollo "Missing field" error in the page. */
function answerShellGraphql(route: Route) {
  const body = route.request().postDataJSON() as { query: string };
  const data: Record<string, unknown> = {};
  for (const def of parse(body.query).definitions) {
    if (def.kind !== Kind.OPERATION_DEFINITION) continue;
    for (const sel of def.selectionSet.selections) {
      if (sel.kind !== Kind.FIELD) continue;
      data[sel.alias?.value ?? sel.name.value] = OBJECT_ROOTS[sel.name.value] ?? [];
    }
  }
  return route.fulfill({ json: { data } });
}

test("member-less user onboards a new org with demo data and is routed into the app", async ({
  page,
}) => {
  // Auth enabled + a token present, but /auth/me reports no org memberships → onboarding gate.
  await page.addInitScript(() => {
    localStorage.setItem("provisa_token", "tok-carol");
  });

  await page.route("**/setup/status", (route) =>
    route.fulfill({
      json: {
        needs_setup: false,
        demo_mode: false,
        auth_enabled: true,
        example_queries: [],
        named_demo: null,
        demo_tour: [],
      },
    }),
  );
  // Firebase config probe from index.html is absent under the stubbed harness.
  await page.route("**/firebase-config.js", (route) =>
    route.fulfill({ body: "", contentType: "application/javascript" }),
  );

  // Membership is empty until the org is created; after that, /auth/me reports the new org so the
  // post-create refresh clears the onboarding gate.
  let created = false;
  await page.route("**/auth/me", (route) =>
    route.fulfill({
      json: {
        user_id: "carol",
        control_plane_id: "e2e-control-plane",
        email: "carol@example.com",
        display_name: "Carol",
        dev_mode: false,
        active_org_id: created ? ORG_ID : null,
        org_memberships: created ? [{ org_id: ORG_ID, org_name: "Carol Co" }] : [],
        assignments: created ? [{ role_id: "org_admin", domain_id: "*" }] : [],
        // As /auth/me answers (auth_router.me): every list sent, empty where nothing is held.
        billing: false,
        env_capabilities: [],
        derived_roles: [],
      },
    }),
  );
  // Silence the GraphQL role/domain bootstrap the AuthProvider fires and the shell's queries.
  await page.route("**/admin/graphql", answerShellGraphql);

  let createBody: Record<string, unknown> | null = null;
  await page.route("**/admin/orgs", (route) => {
    if (route.request().method() !== "POST") return route.continue();
    createBody = route.request().postDataJSON();
    created = true;
    return route.fulfill({
      json: { id: ORG_ID, name: "Carol Co", provisioning_state: "provisioning" },
    });
  });

  // First status poll still provisioning, second flips to ready.
  let statusCalls = 0;
  await page.route(`**/admin/orgs/${ORG_ID}/status`, (route) => {
    statusCalls += 1;
    const state = statusCalls >= 2 ? "ready" : "provisioning";
    return route.fulfill({ json: { id: ORG_ID, name: "Carol Co", provisioning_state: state } });
  });

  await page.goto("/");

  const idInput = page.getByTestId("onboard-org-id");
  // The first page a fresh worker opens waits on the dev server compiling the app's chunks: the
  // form took 7.9s on a cold run, past expect's default 5s; warm, it is well under a second.
  await expect(idInput).toBeVisible({ timeout: 30000 });
  await idInput.fill(ORG_ID);
  await page.getByTestId("onboard-org-name").fill("Carol Co");
  await page.getByTestId("onboard-org-demo").check();
  await page.getByTestId("onboard-org-submit").click();

  await expect(page.getByTestId("onboard-org-provisioning")).toBeVisible();

  // Once provisioning is ready the app binds the org, refetches identity, and routes into the shell
  // on the org's welcome. REQ-1276: "Given an org create finishes on the control plane When the
  // last checkout returns Then the browser is navigated to {org}.<base>/welcome"; on a host that
  // names no org (localhost) that is the in-app route /welcome.
  await page.waitForURL("**/welcome");
  await expect(page.getByTestId("org-welcome")).toBeVisible();
  await expect(page.getByTestId("onboard-org-page")).toHaveCount(0);

  expect(createBody).toEqual(
    expect.objectContaining({ id: ORG_ID, name: "Carol Co", include_demo: true }),
  );
  expect(await page.evaluate(() => localStorage.getItem("provisa_org"))).toBe(ORG_ID);
});

test("member-less user joins an existing org with an invite code and is routed in", async ({
  page,
}) => {
  await page.addInitScript(() => {
    localStorage.setItem("provisa_token", "tok-dave");
  });

  await page.route("**/setup/status", (route) =>
    route.fulfill({
      json: {
        needs_setup: false,
        demo_mode: false,
        auth_enabled: true,
        example_queries: [],
        named_demo: null,
        demo_tour: [],
      },
    }),
  );
  await page.route("**/firebase-config.js", (route) =>
    route.fulfill({ body: "", contentType: "application/javascript" }),
  );

  let joined = false;
  await page.route("**/auth/me", (route) =>
    route.fulfill({
      json: {
        user_id: "dave",
        control_plane_id: "e2e-control-plane",
        email: "dave@example.com",
        display_name: "Dave",
        dev_mode: false,
        active_org_id: joined ? ORG_ID : null,
        org_memberships: joined ? [{ org_id: ORG_ID, org_name: "Carol Co" }] : [],
        assignments: joined ? [{ role_id: "org_admin", domain_id: "*" }] : [],
        // As /auth/me answers (auth_router.me): every list sent, empty where nothing is held.
        billing: false,
        env_capabilities: [],
        derived_roles: [],
      },
    }),
  );
  await page.route("**/admin/graphql", answerShellGraphql);

  let redeemBody: Record<string, unknown> | null = null;
  await page.route("**/auth/redeem-invite", (route) => {
    redeemBody = route.request().postDataJSON();
    joined = true;
    return route.fulfill({ json: { user_id: "dave", org_id: ORG_ID, role_id: "org_admin" } });
  });

  await page.goto("/");

  // A fresh worker's first page, as above.
  await expect(page.getByTestId("onboard-org-mode")).toBeVisible({ timeout: 30000 });
  await page.getByText("Join with an invite").click();
  await page.getByTestId("onboard-org-invite").fill("invite-tok-xyz");
  await page.getByTestId("onboard-org-join-submit").click();

  // REQ-1327: the join enters `/`, which opens the role's first page. The shell's role read is
  // answered empty, so the joined member holds no query right and lands on its own first page.
  await page.waitForURL("**/admin/my-secrets");
  await expect(page.getByTestId("onboard-org-page")).toHaveCount(0);

  expect(redeemBody).toEqual({ token: "invite-tok-xyz" });
  expect(await page.evaluate(() => localStorage.getItem("provisa_org"))).toBe(ORG_ID);
});

// The stubs above answer every GraphQL read, org or none. A multi-tenant server refuses one naming
// no org (REQ-1935), and the prompt that answers that refusal covered this page: the visitor could
// see the create form and not reach it. Playwright's click and fill fail on a covered control.
for (const width of [1280, 1900]) {
  test(`the create form is reachable on a server that refuses a request naming no org (${width})`, async ({
    page,
  }) => {
    await page.setViewportSize({ width, height: 900 });
    await page.addInitScript(() => {
      localStorage.setItem("provisa_token", "tok-erin");
    });
    await page.route("**/setup/status", (route) =>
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
    await page.route("**/firebase-config.js", (route) =>
      route.fulfill({ body: "", contentType: "application/javascript" }),
    );
    await page.route("**/auth/me", (route) =>
      route.fulfill({
        json: {
          user_id: "erin",
          control_plane_id: "e2e-control-plane",
          email: "erin@example.com",
          display_name: "Erin",
          dev_mode: false,
          active_org_id: null,
          org_memberships: [],
          assignments: [],
          billing: false,
          env_capabilities: [],
          derived_roles: [],
        },
      }),
    );
    await page.route("**/auth/bootstrap-status", (route) =>
      route.fulfill({ json: { unclaimed: false } }),
    );
    const unnamed: string[] = [];
    await page.route("**/admin/graphql", (route) => {
      if (route.request().headers()["x-org-provisa"]) return answerShellGraphql(route);
      unnamed.push(route.request().postData() ?? "");
      return route.fulfill({
        status: 401,
        json: { detail: "Org selection required", code: "auth.org_selection_required" },
      });
    });
    let createBody: Record<string, unknown> | null = null;
    await page.route("**/admin/orgs", (route) => {
      if (route.request().method() !== "POST") return route.continue();
      createBody = route.request().postDataJSON();
      return route.fulfill({
        json: { id: ORG_ID, name: "Erin Co", provisioning_state: "provisioning" },
      });
    });
    await page.route(`**/admin/orgs/${ORG_ID}/status`, (route) =>
      route.fulfill({
        json: { id: ORG_ID, name: "Erin Co", provisioning_state: "provisioning" },
      }),
    );

    await page.goto("/");

    // A fresh worker's first page, as above.
    await expect(page.getByTestId("onboard-org-id")).toBeVisible({ timeout: 30000 });
    await page.getByTestId("onboard-org-id").fill(ORG_ID);
    await page.getByTestId("onboard-org-name").fill("Erin Co");
    await page.getByTestId("onboard-org-submit").click();

    await expect(page.getByTestId("onboard-org-provisioning")).toBeVisible();
    await expect(page.getByRole("dialog")).toHaveCount(0);
    expect(createBody).toEqual(expect.objectContaining({ id: ORG_ID, name: "Erin Co" }));
    expect(unnamed).toEqual([]);
  });
}
