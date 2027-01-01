// Copyright (c) 2026 SimpleIsHard LLC
// Canary: 22a45f1d-6bac-46e0-900a-bdb9e19f3a44
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2281 (amended 2026-12-10, ONLY COLUMNS THAT TAKE A ROLE): a foreign-key column is not a
// grounding of its entity: the entity's page shows it under Refers to this entity, with the relationship it
// references the entity through (playgroup_members.pet_id references pets through
// pets-in-playgroups), laid out at 1280 and 1900 wide with nothing pushing the page wider than the
// window.

import { test, expect } from "./coverage";
import { serveRecordsTab } from "./entityRecords";

test.describe.configure({ timeout: 180_000 });

const SHOTS = process.env.PROVISA_RENDER_DIR;

const SCAN = {
  state: "built",
  refreshed_at: "2026-12-10 10:00:00",
  domains: ["pets"],
  error: null,
};

const PET = {
  name: "pet",
  term_id: 7,
  kind: "resolved",
  definition: "An animal in our care",
  normalization: {},
  canonical: [],
  closed: false,
  disclosure: "count",
  survivorship: "most_complete",
  fuzzy_threshold: null,
  text_type: null,
  definition_generated: false,
  name_frequency_threshold: null,
  blocking_keys: null,
  block_size_limit: 1000,
  hub_size_limit: 1000,
  owner: "steward@acme",
  created_at: "2026-12-10T10:00:00Z",
  // Its class term's domains, as GET /admin/entities lists them (entities_router.py): a whole-org
  // term, so the navbar's narrowing of the e2e org's domains never hides it (EntitiesPage.tsx).
  domains: ["*"],
  sources: [],
  hidden_sources: 0,
  scan: SCAN,
};

const grounding = (over: Record<string, unknown>) => ({
  term_id: 7,
  term_name: "pet",
  domain_id: "pets",
  table_id: 1,
  table_name: "pets",
  column_name: "name",
  data_type: "varchar",
  integer: false,
  text: true,
  value_kind: false,
  key: false,
  role: "name",
  key_space: null,
  separator: null,
  text_array: false,
  suggested: { role: "name", key_space: null },
  source: true,
  not_a_source: null,
  references: null,
  ...over,
});

const DETAIL = {
  ...PET,
  can_edit: false,
  attributes: [],
  groundings: [
    grounding({}),
    grounding({
      table_id: 3,
      table_name: "playgroup_members",
      column_name: "pet_id",
      data_type: "integer",
      integer: true,
      text: false,
      role: null,
      suggested: null,
      source: false,
      not_a_source: "foreign_key",
      references: {
        entity: "pet",
        relationship: "pets-in-playgroups",
        table_name: "pets",
        column_name: "id",
      },
    }),
  ],
  hidden_groundings: 0,
  kinds: [],
  aliases: [],
  alias_lists: [],
  exclusions: [],
};

for (const width of [1280, 1900]) {
  test(`the entity's page lists a foreign key under Refers to this entity at ${width}px`, async ({
    page,
  }, testInfo) => {
    await page.route(
      (url) => url.pathname === "/admin/entities",
      (route) =>
        route.fulfill({ json: { can_create: false, entities: [{ ...PET, domains: [] }] } }),
    );
    await page.route(
      (url) => url.pathname === "/admin/entities/pet",
      (route) => route.fulfill({ json: DETAIL }),
    );
    await page.route(
      (url) => url.pathname === "/admin/entities/pet/golden",
      (route) =>
        route.fulfill({
          json: { views: [], hidden_count: 0, domains: [], request_domains: [], built: true },
        }),
    );
    await page.route(
      (url) => url.pathname === "/admin/entities/pet/references",
      (route) => route.fulfill({ json: { references: {}, hidden_count: 0 } }),
    );
    await serveRecordsTab(page, "pet");
    await page.setViewportSize({ width, height: 900 });
    await page.goto("/context/entities?entity=pet");
    const panel = page.getByTestId("entity-detail-pet");
    await expect(panel).toBeVisible({ timeout: 90_000 });
    await panel.getByTestId("entity-tab-sources").click();
    const referencedBy = panel.getByTestId("entity-referenced-by");
    await expect(referencedBy).toBeVisible();
    await expect(referencedBy.getByTestId("entity-referenced-by-3.pet_id")).toContainText(
      "refers to pets.id, by pets-in-playgroups",
    );
    await expect(panel.getByTestId("entity-grounding-3.pet_id")).toHaveCount(0);
    await expect(panel.getByTestId("entity-grounding-1.name")).toBeVisible();
    if (SHOTS) await page.screenshot({ path: `${SHOTS}/entity-referenced-by-${width}.png` });
    await testInfo.attach(`entity-referenced-by-${width}.png`, {
      body: await page.screenshot({ fullPage: false }),
      contentType: "image/png",
    });
    const overflow = await page.evaluate(
      () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
    );
    expect(overflow, "page wider than the window").toBeLessThanOrEqual(0);
  });
}
