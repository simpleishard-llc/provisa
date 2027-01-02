// Copyright (c) 2026 Kenneth Stott
// Canary: cc9934c7-d697-4b65-a654-a1526f13b154
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1251: Admin > Orgs, the open org's requests to join with Approve and Deny, whole in its
// panel at 1280 and 1900 wide, in English and in German. The rows are the routes' answers; the
// signed-in person acts as platform_admin and org_admin of the org they work in.

import { Kind, parse } from "graphql";
import { test, expect } from "./coverage";

test.describe.configure({ timeout: 240_000 });

const SHOTS = process.env.PROVISA_RENDER_DIR;
const ORG = { id: "acme", name: "Acme" };
const ROLES = [
  { id: "org_admin", caps: ["user_management", "org_settings", "observability"] },
  { id: "platform_admin", caps: ["cross_org", "platform_settings"] },
].map(({ id, caps }) => ({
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
}));
const person = (
  id: string,
  display_name: string | null,
  email: string,
  email_verified: boolean,
) => ({
  id,
  user_id: `fb-${id}`,
  email,
  display_name,
  email_verified,
  requested_at: new Date(Date.now() - 3 * 3600_000).toISOString(),
  expires_at: new Date(Date.now() + 6 * 24 * 3600_000).toISOString(),
});

for (const locale of ["en-US", "de-DE"]) {
  test.describe(locale, () => {
    test.use({ locale });
    for (const width of [1280, 1900])
      test(`requests to join are whole in the org's panel at ${width}px`, async ({ page }) => {
        let open = [
          person("jane", "Jane Example", "jane.example@example.test", true),
          person("sol", null, "a.person.with.a.rather.long.address@subsidiary.example.test", false),
          person("ceo", "CEO", "ceo@example.test", false),
        ];
        const decided: string[] = [];
        await page.addInitScript((orgId) => {
          localStorage.setItem("provisa_token", "tok");
          localStorage.setItem("provisa_org", orgId);
        }, ORG.id);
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
              active_org_id: ORG.id,
              org_memberships: [{ org_id: ORG.id, org_name: ORG.name }],
              assignments: ROLES.map((r) => ({ role_id: r.id, domain_id: "*" })),
              billing: false,
              env_capabilities: [],
              derived_roles: [],
            },
          }),
        );
        await page.route("**/admin/graphql", (route) => {
          const { query } = route.request().postDataJSON() as { query: string };
          const data: Record<string, unknown> = {};
          for (const def of parse(query).definitions) {
            if (def.kind !== Kind.OPERATION_DEFINITION) continue;
            for (const sel of def.selectionSet.selections) {
              if (sel.kind !== Kind.FIELD) continue;
              const name = sel.name.value;
              data[sel.alias?.value ?? name] =
                name === "roles"
                  ? ROLES
                  : name === "regionChoices"
                    ? { regions: [], connected: null }
                    : [];
            }
          }
          return route.fulfill({ json: { data } });
        });
        await page.route(/\/admin\/orgs(\?.*)?$/, (route) =>
          route.request().resourceType() === "document"
            ? route.fallback()
            : route.fulfill({
                json: [
                  { ...ORG, created_by: null, created_at: "", isolated_engine: false, tier: null },
                ],
              }),
        );
        await page.route(/\/admin\/invites(\?.*)?$/, (route) => route.fulfill({ json: [] }));
        await page.route(`**/admin/orgs/${ORG.id}/members`, (route) => route.fulfill({ json: [] }));
        await page.route(`**/admin/orgs/${ORG.id}/join-requests`, (route) =>
          route.fulfill({ json: open }),
        );
        await page.route(`**/admin/orgs/${ORG.id}/join-requests/*/*`, (route) => {
          const [id, act] = new URL(route.request().url()).pathname.split("/").slice(-2);
          decided.push(`${act} ${id}`);
          open = open.filter((r) => r.id !== id);
          return route.fulfill({ json: { id, status: act } });
        });

        await page.setViewportSize({ width, height: 900 });
        await page.goto("/admin/orgs");
        await page.getByTestId(`org-row-${ORG.id}`).click({ timeout: 90_000 });
        const section = page.getByTestId(`org-join-requests-${ORG.id}`);
        await expect(section).toBeVisible({ timeout: 30_000 });
        const shot = async (state: string) => {
          if (SHOTS)
            await page.screenshot({
              path: `${SHOTS}/org-join-requests-${locale}-${width}-${state}.png`,
            });
        };
        await shot("open");

        await expect(page.getByTestId("org-join-unverified-jane")).toHaveCount(0);
        for (const id of ["sol", "ceo"]) {
          const mark = page.getByTestId(`org-join-unverified-${id}`);
          await expect(mark).toBeVisible();
          expect(
            await mark
              .locator(".mantine-Badge-label")
              .evaluate((el) => el.scrollWidth - el.clientWidth),
            `the mark of ${id} is whole`,
          ).toBeLessThanOrEqual(0);
        }

        const box = (await section.boundingBox())!;
        for (const id of ["jane", "sol", "ceo"])
          for (const act of ["approve", "deny"]) {
            const button = (await page.getByTestId(`org-join-${act}-${id}`).boundingBox())!;
            expect(button.x + button.width, `${act} ${id} is inside the panel`).toBeLessThanOrEqual(
              box.x + box.width + 1,
            );
          }
        expect(
          await page.evaluate(
            () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
          ),
        ).toBeLessThanOrEqual(0);

        await page.getByTestId("org-join-approve-jane").click();
        await expect(page.getByTestId("org-join-request-jane")).toHaveCount(0);
        await page.getByTestId("org-join-deny-sol").click();
        await expect(page.getByTestId("org-join-request-sol")).toHaveCount(0);
        await page.getByTestId("org-join-deny-ceo").click();
        await expect(page.getByTestId("org-join-requests-empty")).toBeVisible();
        expect(decided).toEqual(["approve jane", "deny sol", "deny ceo"]);
        await shot("empty");
      });
  });
}
