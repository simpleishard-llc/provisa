// Copyright (c) 2026 SimpleIsHard LLC
// Canary: 9d1e5b37-4c6a-4e82-b9f0-3a7c2e8d6f15
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2281 (amended 2026-12-03, AN ENTITY IS A PROPERTY OF ITS TERM; THE ENTITY MAP IS THE ONTOLOGY
// GRAPH FLIPPED): at 1280 and 1900 wide, a term that is an entity opens with Term and Entity tabs,
// the Entity tab showing the entity's panel. REQ-2459: a link to the Entities page's Map tab opens the
// ERD in its Entities view. Nothing pushes the page wider than the window. The term's entity and the
// entity are the routes' answers, so they show whatever the backend holds.

import { test, expect, type Page } from "./coverage";
import { serveEntityTables } from "./entityErd";
import { serveRecordsTab } from "./entityRecords";

test.describe.configure({ timeout: 180_000 });

const SCAN = { state: "built", refreshed_at: "2026-12-03 10:00:00", domains: ["crm"], error: null };

const PARTY = {
  name: "party",
  term_id: 7,
  kind: "resolved",
  definition: "Someone we deal with",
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
  created_at: "2026-12-03T10:00:00Z",
  // Its class term's domains, as GET /admin/entities lists them (entities_router.py): a whole-org
  // term, so the navbar's narrowing of the e2e org's domains never hides it (EntitiesPage.tsx).
  domains: ["*"],
  sources: [],
  hidden_sources: 0,
  scan: SCAN,
};

const DETAIL = {
  ...PARTY,
  can_edit: true,
  // REQ-2281 (amended 2026-12-07): a term grounding no table gives its entity no attributes.
  attributes: [],
  groundings: [],
  hidden_groundings: 0,
  kinds: [],
  aliases: [],
  // REQ-2281 (amended 2026-12-08): the entity's alias lists, an answer field the panel reads.
  alias_lists: [],
  exclusions: [],
};

async function overflow(page: Page) {
  return page.evaluate(
    () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
  );
}

for (const width of [1280, 1900]) {
  test(`a term that is an entity has an Entity tab at ${width}px`, async ({ page }, testInfo) => {
    // Every term reads as the entity party's term.
    await page.route(
      (url) => /^\/admin\/glossary\/terms\/\d+$/.test(url.pathname),
      async (route) => {
        if (route.request().method() !== "GET") return route.continue();
        const response = await route.fetch();
        route.fulfill({ response, json: { ...(await response.json()), entity: "party" } });
      },
    );
    await page.route(
      (url) => url.pathname === "/admin/entities/party/golden",
      (route) =>
        route.fulfill({
          json: { views: [], hidden_count: 0, domains: [], request_domains: [], built: true },
        }),
    );
    await page.route(
      (url) => url.pathname === "/admin/entities/party",
      (route) => route.fulfill({ json: DETAIL }),
    );
    await serveRecordsTab(page, "party");
    await page.setViewportSize({ width, height: 900 });
    await page.goto("/context/ontology");
    const first = page.locator("[data-testid^='glossary-item-']").first();
    await expect(first).toBeVisible({ timeout: 90_000 });
    await first.click();
    await expect(page.getByTestId("term-detail-tabs")).toBeVisible();
    await page.getByTestId("term-detail-tab-entity").click();
    await expect(page.getByTestId("entity-detail-party")).toBeVisible();
    await page.screenshot({ path: testInfo.outputPath(`term-entity-tab-${width}.png`) });
    expect(await overflow(page), "the Entity tab is wider than the window").toBeLessThanOrEqual(0);
  });

  test(`a link to the entity map opens the ERD in Entities at ${width}px`, async ({
    page,
  }, testInfo) => {
    await page.route(
      (url) => url.pathname === "/admin/entities",
      (route) => route.fulfill({ json: { can_create: true, entities: [PARTY] } }),
    );
    await serveEntityTables(page, ["party"]);
    await page.setViewportSize({ width, height: 900 });
    await page.goto("/context/entities?tab=map");
    await expect(page).toHaveURL(/view=erd/, { timeout: 90_000 });
    await expect(page.getByTestId("erd-panel")).toBeVisible({ timeout: 90_000 });
    // Its box, by the control that expands it to its tables.
    const box = page.getByTestId("graph-box-toggle-e:party");
    await expect(box).toBeVisible({ timeout: 90_000 });
    await expect(box).toHaveAccessibleName(/^Expand /);
    await page.screenshot({ path: testInfo.outputPath(`entity-erd-${width}.png`) });
    expect(await overflow(page), "the ERD is wider than the window").toBeLessThanOrEqual(0);
    await box.click();
    await expect(box).toHaveAccessibleName(/^Collapse /);
  });
}
