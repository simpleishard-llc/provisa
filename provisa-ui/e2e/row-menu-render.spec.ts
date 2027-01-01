// Copyright (c) 2026 Kenneth Stott
// Canary: 9ff54ba2-db5b-401f-ad40-4499ae96e804
// Canary: placeholder
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277 rule 13: a list row's actions are one overflow menu. Rendered on the discovery run's
// proposals at 1280 and 1900 wide, the menu of a row open. The run and its proposals are the
// routes' answers; the page is the harness's own.

import { writeFileSync } from "node:fs";
import type { Page, Route } from "@playwright/test";
import { test, expect } from "./coverage";

test.describe.configure({ timeout: 240_000 });

const SCOPE = {
  kinds: ["foreign_keys", "semantics"],
  source_domains: ["sales"],
  source_tables: null,
  target_same_as_source: true,
  target_domains: [],
  target_tables: null,
  vendor: null,
  model: null,
  threshold: 0.7,
  samples_per_column: 5,
  measure_cutoff: null,
  sample_size: 10000,
  contained_at: 0.95,
  shared_ceiling: 0.6,
  either_way: false,
};

const REPORT = {
  suggestions: 2,
  stored_ids: [501, 502],
  removed: { existing: 0, rejected: 0 },
  foreign_keys: { found: 1, suggested: 1 },
  semantics: {
    suggested: 1,
    empty_reason: null,
    requests_total: 1,
    requests_done: 1,
    split: 0,
    proposed: 1,
    invalid: 0,
    below_threshold: 0,
    threshold: 0.7,
    cut_short: 0,
    unreadable: 0,
    failed: [],
    stopped: false,
  },
  model: null,
};

const run = (status: "running" | "done") => ({
  id: 7,
  status,
  scope: SCOPE,
  model: null,
  requests_total: 1,
  requests_done: status === "done" ? 1 : 0,
  suggestions: 2,
  report: status === "done" ? REPORT : null,
  error: null,
  stop_requested: false,
  stopped_by: null,
  started_by: "admin",
  started_at: new Date().toISOString(),
  finished_at: status === "done" ? new Date().toISOString() : null,
});

const proposal = (id: number, column: string, kind: string, confidence: number) => ({
  id,
  run_id: 7,
  kind,
  score: confidence,
  key_match: 0.95,
  likely_coincidence: false,
  measured: true,
  measure: null,
  check: "passed",
  acceptable: true,
  source_table_id: 1,
  source_column: column,
  target_table_id: 2,
  target_column: "id",
  cardinality: "many-to-one",
  confidence,
  scored: null,
  reasoning: "Each order names its customer",
  suggested_name: `orders-${column}`,
  reason: null,
  answer: null,
  decidable: true,
  reduced_information: false,
  admitted_on_key_values: false,
  needs_columns: false,
  dimension: null,
  via: null,
});

const PROPOSALS = [
  proposal(501, "customer_id", "semantics", 0.95),
  { ...proposal(502, "store_id", "foreign_keys", 1), key_match: null, check: "not_checked" },
];

// The page reads the runs once as running; each later reading has it done, with its proposals.
async function answer(page: Page) {
  let listed = false;
  await page.route(
    (url) => url.pathname.endsWith("/admin/discover/runs"),
    (route: Route) => {
      const status = listed ? "done" : "running";
      listed = true;
      return route.fulfill({ json: { runs: [run(status)] } });
    },
  );
  await page.route(
    (url) => url.pathname.endsWith("/admin/discover/runs/7"),
    (route: Route) => route.fulfill({ json: { run: run("done") } }),
  );
  await page.route(
    (url) => url.pathname.endsWith("/admin/discover/runs/7/proposals"),
    (route: Route) =>
      route.fulfill({
        json: { proposals: PROPOSALS, threshold: 0.7, kept_at: 0.7, score_filter: null },
      }),
  );
  // REQ-2371: an ended run is also read for tables that look like an external MDM's crosswalk.
  await page.route(
    (url) => url.pathname.endsWith("/admin/discover/runs/7/mdm-mappings"),
    (route: Route) => route.fulfill({ json: { suggestions: [], unread: [] } }),
  );
}

const overflow = (page: Page) =>
  page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);

for (const width of [1280, 1900]) {
  test(`a proposal row's actions are one menu at ${width}px`, async ({ page }) => {
    await answer(page);
    await page.setViewportSize({ width, height: 900 });
    await page.goto("/relationships");
    await page.getByTestId("rels-discover").click({ timeout: 90_000 });
    const row = page.getByTestId("proposal-501");
    await expect(row).toBeVisible({ timeout: 60_000 });
    // REQ-413: each row's check stands beside its Score, in sight before the table is scrolled.
    const table = (await page.getByTestId("discover-proposals-scroll").boundingBox())!;
    for (const [id, said] of [
      [501, "Passed"],
      [502, "Not checked"],
    ] as const) {
      const badge = page.getByTestId(`proposal-check-${id}`).getByText(said);
      await expect(badge).toBeVisible();
      const box = (await badge.boundingBox())!;
      expect(box.x).toBeGreaterThanOrEqual(table.x);
      expect(box.x + box.width).toBeLessThanOrEqual(table.x + table.width);
      expect(
        await badge.evaluate((el) => el.scrollWidth - el.clientWidth),
        "the badge's words are cut",
      ).toBeLessThanOrEqual(0);
    }
    const menu = page.getByTestId("proposal-menu-501");
    await expect(menu).toHaveAccessibleName(/^Actions for /);
    await expect(row.getByRole("button")).toHaveCount(1);
    await menu.click();
    await expect(page.getByTestId("proposal-edit-501")).toBeVisible();
    expect(await overflow(page), "page wider than the window").toBeLessThanOrEqual(0);
    const shot = await page.screenshot();
    if (process.env.PROVISA_E2E_RENDER_DIR)
      writeFileSync(`${process.env.PROVISA_E2E_RENDER_DIR}/proposal-row-menu-${width}.png`, shot);
    await test
      .info()
      .attach(`proposal-row-menu-${width}.png`, { body: shot, contentType: "image/png" });
  });
}
