// Copyright (c) 2026 Kenneth Stott
// Canary: 17d9b4e6-8c03-4f5a-a2e1-90b6d3f7c85e
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2371 (amended 2026-12-24, DISCOVERY SUGGESTS THE VIEW INTO THE CANONICAL MDM TABLE): a
// finished run names a table that looks like an external MDM's crosswalk; its view is reviewed, a
// system whose keys fit two tables is chosen, and the view is created. Laid out at 1280 and 1900
// wide with nothing pushing the page or the dialog wider. The run and the suggestion are the
// routes' answers; tests/integration/test_mdm_mapping_suggested_e2e.py runs them on a real server.

import { writeFileSync } from "node:fs";
import type { Page, Route, TestInfo } from "@playwright/test";
import { test, expect } from "./coverage";
import {
  PREVIEW_BOTH,
  SQL_BOTH,
  SUGGESTION,
} from "../src/components/relationships/__tests__/mdmSuggestion";

test.describe.configure({ timeout: 240_000 });

const RUN = {
  id: 7,
  status: "done",
  scope: {
    kinds: ["foreign_keys"],
    source_domains: ["mdm"],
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
  },
  model: null,
  requests_total: 0,
  requests_done: 0,
  suggestions: 0,
  report: {
    suggestions: 0,
    stored_ids: [],
    removed: { existing: 0, rejected: 0 },
    foreign_keys: { found: 0, suggested: 0 },
  },
  error: null,
  stop_requested: false,
  stopped_by: null,
  started_by: "steward",
  started_at: "2026-12-24T10:00:00Z",
  finished_at: "2026-12-24T10:00:05Z",
};

async function serve(page: Page): Promise<unknown[]> {
  const created: unknown[] = [];
  const at = async (path: string, json: unknown) =>
    page.route(
      (url) => url.pathname.endsWith(`/admin/discover${path}`),
      (route: Route) => route.fulfill({ json }),
    );
  await at("/runs", { runs: [RUN] });
  await at("/runs/7", { run: RUN });
  await at("/runs/7/proposals", {
    proposals: [],
    threshold: 0.7,
    kept_at: 0.7,
    score_filter: null,
  });
  await at("/runs/7/mdm-mappings", { suggestions: [SUGGESTION], unread: [] });
  await at("/mdm-mappings/sql", { sql: SQL_BOTH, preview: PREVIEW_BOTH });
  await page.route(
    (url) => url.pathname.endsWith("/admin/discover/mdm-mappings"),
    (route: Route) => {
      created.push(route.request().postDataJSON());
      return route.fulfill({ json: { name: SUGGESTION.name, status: "created" } });
    },
  );
  return created;
}

async function laidOut(page: Page, testInfo: TestInfo, shot: string) {
  const body = await page.screenshot();
  if (process.env.PROVISA_E2E_RENDER_DIR)
    writeFileSync(`${process.env.PROVISA_E2E_RENDER_DIR}/${shot}`, body);
  await testInfo.attach(shot, { body, contentType: "image/png" });
  const wider = await page.evaluate(() =>
    [document.documentElement, ...document.querySelectorAll(".modal-layout__body")].map(
      (el) => el.scrollWidth - el.clientWidth,
    ),
  );
  expect(Math.max(...wider), "wider than its box").toBeLessThanOrEqual(0);
}

for (const width of [1280, 1900]) {
  test(`a suggested MDM mapping is reviewed and created at ${width}`, async ({
    page,
  }, testInfo) => {
    await page.addInitScript(() => localStorage.setItem("provisa_tour_seen", "true"));
    const created = await serve(page);
    await page.setViewportSize({ width, height: 1000 });
    await page.goto("/relationships?discover=7");
    const line = page.getByTestId("mdm-mapping-0");
    await expect(line).toContainText("mdm.xref looks like", { timeout: 90_000 });
    await laidOut(page, testInfo, `mdm-suggested-line-${width}.png`);

    await page.getByTestId("mdm-mapping-review-0").click();
    const create = page.getByTestId("mdm-mapping-create");
    await expect(create).toBeDisabled();
    await laidOut(page, testInfo, `mdm-suggested-review-${width}.png`);
    await page.getByTestId("mdm-mapping-pick-1").click();
    await page.getByRole("option", { name: /^stripe\.customers/ }).click();
    await expect(create).toBeEnabled();
    await page.getByTestId("mdm-mapping-uncovered").scrollIntoViewIfNeeded();
    await laidOut(page, testInfo, `mdm-suggested-counts-${width}.png`);

    await create.click();
    await expect(line).toContainText("was created and marked as an MDM mapping");
    expect(created).toEqual([{ name: SUGGESTION.name, domain_id: "mdm", sql: SQL_BOTH }]);
  });
}
