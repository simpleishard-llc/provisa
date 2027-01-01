// Copyright (c) 2026 SimpleIsHard LLC
// Canary: b7a1d3c4-52fe-4c0b-8e16-9d40c7e5a218
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2281 (amended 2026-12-24, AN ENTITY CAN ALSO BE STARTED FROM THE ENTITIES PAGE): + Entity on
// the Entities page asks for the term, opens Make an entity's form on the one picked, and the
// entity made opens in the panel. Where no term fits, the glossary's new-term form opens with the
// name typed. Laid out at 1280 and 1900 wide with nothing pushing the page wider than the window.
// The terms, groundings and entities are the routes' answers; the rules are the server's own tests.

import { test, expect, type Page, type TestInfo } from "./coverage";
import { serveRecordsTab } from "./entityRecords";

test.describe.configure({ timeout: 180_000 });

const SHOTS = process.env.PROVISA_RENDER_DIR;

const TERMS = [
  {
    term_id: 1,
    name: "vessel",
    definition: "A ship we insure, by its name or IMO number.",
    domains: ["pet-store"],
    tables: [
      { table_id: 1, name: "pet_store.vessels" },
      { table_id: 2, name: "pet_store.insured_vessels" },
    ],
    hidden_tables: 0,
    entity: null,
    refusal: null,
  },
  {
    term_id: 2,
    name: "harbor",
    definition: "Where a ship docks.",
    domains: ["pet-store"],
    tables: [],
    hidden_tables: 0,
    entity: null,
    refusal: {
      code: "entity.term_without_name_or_identifier",
      params: { term: "harbor" },
      message: "Term 'harbor' has no name or identifier grounding",
    },
  },
  {
    term_id: 3,
    name: "party",
    definition: "Someone we deal with.",
    domains: ["pet-store"],
    tables: [{ table_id: 3, name: "pet_store.customers" }],
    hidden_tables: 2,
    entity: "party",
    refusal: {
      code: "entity.name_taken",
      params: { name: "party" },
      message: "An entity named 'party' already exists",
    },
  },
];

const VESSEL_NAME = {
  term_id: 1,
  term_name: "vessel",
  domain_id: "pet-store",
  table_id: 1,
  table_name: "vessels",
  column_name: "vessel_name",
  alias: null,
  column_alias: null,
  data_type: "varchar",
  integer: false,
  text: true,
  value_kind: false,
  key: false,
  role: null,
  key_space: null,
  separator: null,
  text_array: false,
  suggested: { role: "name", key_space: null },
  source: false,
  not_a_source: "role_unconfirmed",
  references: null,
};

// As GET /admin/entities lists it (entities_router.py): never scanned yet.
const VESSEL = {
  name: "vessel",
  term_id: 1,
  hub_table_id: 1001,
  kind: "resolved",
  definition: "A ship we insure, by its name or IMO number.",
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
  created_at: "2026-12-24T10:00:00Z",
  domains: ["pet-store"],
  sources: [
    {
      domain_id: "pet-store",
      table_id: 1,
      table_name: "vessels",
      column_name: "vessel_name",
      term_id: 1,
      role: "name",
      key_space: null,
      survivorship: null,
    },
  ],
  hidden_sources: 0,
  scan: { state: "never", refreshed_at: null, built_at: null, domains: [], error: null },
};

const VESSEL_DETAIL = {
  ...VESSEL,
  can_edit: true,
  attributes: [],
  groundings: [{ ...VESSEL_NAME, role: "name", source: true, not_a_source: null }],
  hidden_groundings: 0,
  kinds: [],
  aliases: [],
  alias_lists: [],
  exclusions: [],
};

/** The entities' routes: no entity until one is made. Returns what was posted. */
async function serve(page: Page) {
  const posted: Record<string, unknown>[] = [];
  await page.route(
    (url) => url.pathname === "/admin/entities",
    (route) => {
      if (route.request().method() === "POST") {
        posted.push(route.request().postDataJSON());
        return route.fulfill({ json: { name: "vessel" } });
      }
      return route.fulfill({
        json: { can_create: true, entities: posted.length === 0 ? [] : [VESSEL] },
      });
    },
  );
  await page.route(
    (url) => url.pathname === "/admin/entities/terms",
    (route) => route.fulfill({ json: { terms: TERMS } }),
  );
  await page.route(/\/admin\/entities\/terms\/1\/groundings$/, (route) =>
    route.fulfill({
      json: {
        term_id: 1,
        entity: null,
        can_create: true,
        hidden_groundings: 0,
        kinds: [],
        groundings: [VESSEL_NAME],
      },
    }),
  );
  await page.route(
    (url) => url.pathname === "/admin/entities/vessel",
    (route) => route.fulfill({ json: VESSEL_DETAIL }),
  );
  await page.route(
    (url) => url.pathname === "/admin/entities/vessel/golden",
    (route) =>
      route.fulfill({
        json: { views: [], hidden_count: 0, domains: [], request_domains: [], built: true },
      }),
  );
  await serveRecordsTab(page, "vessel");
  return posted;
}

async function shot(page: Page, testInfo: TestInfo, name: string) {
  if (SHOTS) await page.screenshot({ path: `${SHOTS}/${name}.png` });
  await testInfo.attach(`${name}.png`, {
    body: await page.screenshot({ fullPage: false }),
    contentType: "image/png",
  });
  const overflow = await page.evaluate(
    () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
  );
  expect(overflow, `${name}: page wider than the window`).toBeLessThanOrEqual(0);
}

for (const width of [1280, 1900]) {
  test(`+ Entity makes an entity from the term picked at ${width}px`, async ({
    page,
  }, testInfo) => {
    const posted = await serve(page);
    await page.setViewportSize({ width, height: 900 });
    await page.goto("/context/entities");
    // The empty list offers the header's own button.
    await expect(page.getByTestId("entities-empty-state-action")).toBeVisible({ timeout: 90_000 });
    await shot(page, testInfo, `entities-empty-${width}`);
    await page.getByTestId("entities-add").click();
    const terms = page.getByTestId("new-entity-terms");
    await expect(terms.locator("[data-testid^='new-entity-term-']")).toHaveCount(3);
    await expect(terms.locator("[data-testid^='new-entity-term-']").first()).toContainText(
      "vessel",
    );
    await expect(page.getByTestId("new-entity-reason-2")).toContainText("harbor");
    await expect(page.getByTestId("new-entity-fix-3")).toHaveAttribute(
      "href",
      "/context/entities?entity=party",
    );
    await shot(page, testInfo, `new-entity-terms-${width}`);

    await page.getByTestId("new-entity-term-1").click();
    await expect(page.getByTestId("term-entity-role-1.vessel_name")).toHaveValue("Name");
    await shot(page, testInfo, `new-entity-form-${width}`);
    await page.getByTestId("term-entity-submit").click();
    await expect(page).toHaveURL(/\/context\/entities\?.*entity=vessel/);
    await expect(page.getByTestId("entity-row-vessel")).toBeVisible();
    await expect(page.getByTestId("entity-detail-vessel")).toBeVisible();
    await expect(page.getByTestId("new-entity")).toHaveCount(0);
    await shot(page, testInfo, `new-entity-made-${width}`);
    expect(posted).toHaveLength(1);
    expect(posted[0]).toMatchObject({ term_id: 1 });
  });
}

test("where no term fits, the glossary's new-term form opens with the name typed", async ({
  page,
}, testInfo) => {
  await serve(page);
  await page.setViewportSize({ width: 1280, height: 900 });
  await page.goto("/context/entities");
  await page.getByTestId("entities-add").click({ timeout: 90_000 });
  await page.getByTestId("new-entity-search").fill("cargo hold");
  await expect(page.getByTestId("new-entity-none")).toBeVisible();
  await shot(page, testInfo, "new-entity-no-match-1280");
  await page.getByTestId("new-entity-create-term").click();
  await expect(page.getByTestId("glossary-add-name-input")).toHaveValue("cargo hold");
  await shot(page, testInfo, "new-term-from-entity-1280");
});
