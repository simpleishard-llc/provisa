// Copyright (c) 2026 Kenneth Stott
// Canary: e9c40085-2045-40fe-9667-31439841767f
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2060 (amended 2026-12-09): a held platform_admin acts only when the request names it, and a
// request naming no role acts as the default role alone. A user holding platform_admin and
// org_admin, acting as org_admin, is refused the Orgs page and offered platform_admin; switching
// to it loads the orgs and the invitations, every one of those calls naming platform_admin.
//
// The core lane's backend runs without sign-in, where any named role is honoured, so the signed-in
// identity is the one /auth/me reports here and the platform-plane endpoints apply the server's
// rule (provisa/auth/middleware.py, tests/unit/test_middleware_acting_roles_only.py) before the
// real backend answers: a call not naming platform_admin is refused 403, as the server refuses it.
// The coverage fixture fails the test on the browser error any refused call logs.

import type { Route } from "@playwright/test";
import { Kind, parse } from "graphql";
import { test, expect, BACKEND_URL } from "./coverage";

const PLATFORM_ADMIN = "platform_admin";

function role(id: string, caps: string[]) {
  return {
    id,
    description: id,
    capabilities: caps,
    effectiveCapabilities: caps,
    effectiveDomains: ["*"],
    effectiveResidencyValues: [],
    demonstrated: [],
    domainAccess: ["*"],
    parents: [],
    standard: true,
    residencyValues: [],
    inactivityDays: null,
    sessionVars: [],
    rateLimit: null,
  };
}

// The two roles the signed-in user holds, as the roles query answers them.
const HELD_ROLES = [
  role("org_admin", ["user_management", "org_settings", "observability"]),
  role(PLATFORM_ADMIN, ["cross_org", "platform_settings"]),
];

/** Root fields whose value is an object, not a list. */
const OBJECT_ROOTS: Record<string, unknown> = {
  regionChoices: { regions: [], connected: null },
};

/** The shell's GraphQL reads, each answered with every root field its document selects: the held
 * roles for `roles`, empty lists elsewhere. */
function answerShellGraphql(route: Route) {
  const body = route.request().postDataJSON() as { query: string };
  const data: Record<string, unknown> = {};
  for (const def of parse(body.query).definitions) {
    if (def.kind !== Kind.OPERATION_DEFINITION) continue;
    for (const sel of def.selectionSet.selections) {
      if (sel.kind !== Kind.FIELD) continue;
      const name = sel.name.value;
      data[sel.alias?.value ?? name] = name === "roles" ? HELD_ROLES : (OBJECT_ROOTS[name] ?? []);
    }
  }
  return route.fulfill({ json: { data } });
}

test("a platform admin acting as org_admin switches to platform_admin and loads orgs and invites", async ({
  page,
  request,
}) => {
  test.setTimeout(120_000);
  // The org the backend serves, which the signed-in user is a member of.
  const orgsRes = await request.get(`${BACKEND_URL}/admin/orgs`);
  expect(orgsRes.ok(), `backend /admin/orgs: ${orgsRes.status()}`).toBeTruthy();
  const orgs = (await orgsRes.json()) as { id: string; name: string }[];
  expect(orgs.length).toBeGreaterThan(0);
  const org = orgs[0];
  // An invitation to that org, so the invitations view has a row to load.
  const inviteRes = await request.post(`${BACKEND_URL}/admin/invites`, {
    data: { org_id: org.id, role_id: null, expires_in_days: 1, max_uses: 1 },
  });
  expect(inviteRes.ok(), `backend POST /admin/invites: ${inviteRes.status()}`).toBeTruthy();
  const invite = (await inviteRes.json()) as { token: string };

  await page.addInitScript(
    ([orgId]) => {
      localStorage.setItem("provisa_token", "tok-platform-admin");
      localStorage.setItem("provisa_org", orgId);
      // The user last acted as org_admin.
      localStorage.setItem("provisa_role", "org_admin");
    },
    [org.id],
  );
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
  await page.route("**/auth/me", (route) =>
    route.fulfill({
      json: {
        user_id: "root",
        control_plane_id: "e2e-control-plane",
        email: "root@example.com",
        display_name: "Root",
        dev_mode: false,
        active_org_id: org.id,
        org_memberships: [{ org_id: org.id, org_name: org.name }],
        assignments: [
          { role_id: "org_admin", domain_id: "*" },
          { role_id: PLATFORM_ADMIN, domain_id: "*" },
        ],
        billing: false,
        env_capabilities: [],
        derived_roles: [],
      },
    }),
  );
  await page.route("**/admin/graphql", answerShellGraphql);

  // The platform-plane calls, with the roles each named, and the server's rule applied to them.
  const platformCalls: { path: string; roles: string[]; status: number }[] = [];
  const platformPlane = (route: Route) => {
    const req = route.request();
    // The page itself (/admin/orgs opened in the address bar) is the SPA, not an API call.
    if (req.resourceType() === "document") return route.fallback();
    const path = new URL(req.url()).pathname;
    const roles = (req.headers()["x-provisa-role"] ?? "")
      .split(",")
      .map((r) => r.trim())
      .filter(Boolean);
    if (!roles.includes(PLATFORM_ADMIN)) {
      platformCalls.push({ path, roles, status: 403 });
      return route.fulfill({
        status: 403,
        json: {
          detail: `${path} needs cross_org; the request acts as ${roles.join(",") || "the default role"}`,
        },
      });
    }
    return route.fetch().then((res) => {
      platformCalls.push({ path, roles, status: res.status() });
      return route.fulfill({ response: res });
    });
  };
  await page.route(/\/admin\/orgs(\?.*)?$/, platformPlane);
  await page.route(/\/admin\/invites(\?.*)?$/, platformPlane);

  await page.goto("/admin/orgs");
  // Acting as org_admin the page is refused, and the held role that grants it is offered.
  const offer = page.getByTestId(`role-switch-${PLATFORM_ADMIN}`);
  await expect(offer).toBeVisible({ timeout: 60_000 });
  expect(platformCalls).toEqual([]);

  await offer.click();

  // The orgs list loads with the backend's orgs.
  await expect(page.getByTestId(`org-tier-${org.id}`)).toBeVisible({ timeout: 30_000 });
  // The invitations view loads with the invitation made above.
  await page.getByTestId("orgs-view-invites").click();
  await expect(page.getByTestId(`invite-row-${invite.token}`)).toBeVisible({ timeout: 30_000 });

  await expect
    .poll(() => platformCalls.map((c) => c.path).sort())
    .toEqual(expect.arrayContaining(["/admin/invites", "/admin/orgs"]));
  for (const call of platformCalls) {
    expect(call.roles, call.path).toContain(PLATFORM_ADMIN);
    expect(call.status, call.path).toBe(200);
  }
});
