// Copyright (c) 2026 SimpleIsHard LLC
// Canary: 4c7a1e93-6b25-4d80-a3f9-8e2d5b0c7a16
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2281 (amended 2026-12-01): the Entities page's Review tab (the entity relationship review in
// relationship discovery's layout: the waiting relationships by score with their thresholds, the
// bulk accept and reject bar once rows are selected, the automatic applications and the rejected
// ones, each row's own name and a name conflict, REQ-2371) and the Settings tab's
// thresholds lay out at 1280 and 1900 wide, with nothing pushing the
// page wider than the window. The review is the route's answer, so every section shows whatever the
// backend holds.

import { test, expect } from "./coverage";

test.describe.configure({ timeout: 180_000 });

const item = (id: string, over: Record<string, unknown> = {}) => ({
  relationship_id: id,
  alias: null,
  domain_id: "gleif",
  table_id: 3,
  table_name: "level2_relationship_records",
  source_column: `${id}_parent_lei`,
  target_table_id: 4,
  target_table_name: "level1_legal_entities",
  target_column: "lei",
  cardinality: "many-to-one",
  relation_kind_confirmed: false,
  row_entity: "lei",
  end_entity: "lei",
  options: ["PARENT_OF", "CHILD_OF"],
  own_type: `BELONGS_TO_${id.toUpperCase()}`,
  own_inverse: `INVERSE_OF_BELONGS_TO_${id.toUpperCase()}`,
  own_name: `BELONGS_TO_${id.toUpperCase()}`,
  state: "review",
  edge_type: null,
  guess: "CHILD_OF",
  confidence: 0.95,
  guess_error: null,
  signals: { confidence: 0.95, domain_fit: 1, shape_fit: 0.25, resolution: null, agreement: null },
  score: 0.62,
  auto_undone: false,
  reason: null,
  ...over,
});

const REVIEW = {
  items: [
    item("direct"),
    item("ultimate", { score: 0.81, guess: "PARENT_OF" }),
    item("failed", { score: null, signals: null, guess: null, guess_error: "no key" }),
    item("region", {
      end_entity: "region",
      options: [],
      state: "conflict",
      own_type: null,
      own_inverse: null,
      guess: null,
      score: null,
    }),
  ],
  applied: [item("branch", { state: "auto", edge_type: "CHILD_OF", score: 0.93 })],
  rejected: [item("fund", { state: "rejected", reason: "a fund is not a parent" })],
  typed: [],
  hidden_count: 2,
  thresholds: { auto_threshold: 0.9, floor: 0.3, can_edit: true },
  types: [],
  can_decide: true,
};

for (const width of [1280, 1900]) {
  test(`the Review and Settings tabs lay out at ${width}px`, async ({ page }, testInfo) => {
    await page.route(
      (url) => url.pathname === "/admin/entities",
      (route) => route.fulfill({ json: { can_create: true, entities: [] } }),
    );
    await page.route(
      (url) => url.pathname === "/admin/entity-graph/review",
      (route) => route.fulfill({ json: REVIEW }),
    );
    await page.route(
      (url) => url.pathname === "/admin/entity-graph/thresholds",
      (route) => route.fulfill({ json: REVIEW.thresholds }),
    );
    await page.route(
      (url) => url.pathname === "/admin/entity-text/status",
      (route) => route.fulfill({ json: { line: "Text scan: idle", items: [], can_scan: false } }),
    );
    await page.route(
      (url) => url.pathname === "/admin/entity-text/settings",
      (route) =>
        route.fulfill({
          json: { types: [], placement: "server", budget: 200, entities: [], can_edit: false },
        }),
    );
    await page.setViewportSize({ width, height: 1100 });
    await page.goto("/context/entities?tab=review");
    await expect(page.getByTestId("entity-review-item-direct")).toBeVisible({ timeout: 90_000 });
    await page.getByTestId("entity-review-item-direct").getByRole("checkbox").check();
    await expect(page.getByTestId("entity-review-bulk")).toBeVisible();
    await expect(page.getByTestId("entity-review-applied-branch")).toBeVisible();
    await expect(page.getByTestId("entity-review-rejected-fund")).toBeVisible();
    // REQ-2371 (amended 2026-12-02): each row's own name, and an own name another type holds.
    await expect(page.getByTestId("entity-review-own-direct")).toBeVisible();
    await expect(page.getByTestId("entity-review-conflict-region")).toBeVisible();
    await testInfo.attach(`entity-review-${width}.png`, {
      body: await page.screenshot({ fullPage: true }),
      contentType: "image/png",
    });
    let overflow = await page.evaluate(
      () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
    );
    expect(overflow, "page wider than the window").toBeLessThanOrEqual(0);

    await page.getByTestId("entities-tab-settings").click();
    await expect(page.getByTestId("entity-thresholds-auto")).toHaveValue("90%");
    await expect(page.getByTestId("entity-thresholds-save")).toBeVisible();
    await testInfo.attach(`entity-thresholds-${width}.png`, {
      body: await page.screenshot({ fullPage: true }),
      contentType: "image/png",
    });
    overflow = await page.evaluate(
      () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
    );
    expect(overflow, "page wider than the window").toBeLessThanOrEqual(0);
  });
}
