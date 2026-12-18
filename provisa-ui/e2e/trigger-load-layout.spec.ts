// Copyright (c) 2026 Kenneth Stott
// Canary: 6e2d9a4b-7c15-4f38-b9a0-3d8e1f6c5b27
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2054 (TRIGGER LOAD): the load view under the triggers on Admin > Triggers, at 1280 and at
// 1900 wide: its three lists are inside the page and nothing pushes the page wider than the
// window. The load is the route's answer; the page and its triggers are the harness's own.

import { writeFileSync } from "node:fs";
import type { Page, Route } from "@playwright/test";
import { test, expect } from "./coverage";

test.describe.configure({ timeout: 240_000 });

const TOTAL = {
  __typename: "TriggerLoadTotalType",
  ownerKind: "hand",
  ownerId: null,
  skipped: 0,
  failed: 0,
  rows: 120,
};
const RUN = {
  __typename: "TriggerLoadRunType",
  ownerKind: "hand",
  ownerId: null,
  firedBy: null,
  dueAt: "2026-12-16T02:00:00+00:00",
  cpuMs: 30,
  rows: 12,
  engineMs: 400,
  outcome: "succeeded",
  error: null,
};
const LOAD = {
  __typename: "TriggerLoadType",
  since: "2026-12-15T02:00:00+00:00",
  windowHours: 24,
  rankBy: "time",
  topTriggers: [
    {
      ...TOTAL,
      triggerId: "hourly-revenue-rollup-for-every-region-and-currency",
      runs: 24,
      skipped: 3,
      failed: 1,
      totalMs: 7_250_000,
      cpuMs: 912_000,
      engineMs: 6_800_000,
      maxWaitMs: 64_000,
    },
    {
      ...TOTAL,
      triggerId: "nightly-purge",
      runs: 1,
      totalMs: 42_000,
      cpuMs: 1200,
      engineMs: 40_000,
      maxWaitMs: 0,
    },
  ],
  topOwners: [
    {
      ...TOTAL,
      triggerId: null,
      runs: 25,
      skipped: 3,
      failed: 1,
      totalMs: 7_292_000,
      cpuMs: 913_200,
      engineMs: 6_840_000,
      maxWaitMs: 64_000,
    },
  ],
  overlapped: [
    {
      ...RUN,
      triggerId: "hourly-revenue-rollup-for-every-region-and-currency",
      startedAt: "2026-12-16T03:00:00+00:00",
      waitMs: 0,
      durationMs: 410_000,
    },
  ],
  skipped: [
    {
      ...RUN,
      triggerId: "hourly-revenue-rollup-for-every-region-and-currency",
      startedAt: "2026-12-16T04:00:00+00:00",
      waitMs: 0,
      durationMs: 0,
      outcome: "skipped",
    },
  ],
  waited: [
    {
      ...RUN,
      triggerId: "nightly-purge",
      startedAt: "2026-12-16T02:01:04+00:00",
      waitMs: 64_000,
      durationMs: 42_000,
    },
  ],
};

const answer = (page: Page) =>
  page.route("**/admin/graphql", async (route: Route) => {
    const body = route.request().postDataJSON() as { operationName?: string } | null;
    if (body?.operationName !== "TriggerLoad") return route.fallback();
    return route.fulfill({ json: { data: { triggerLoad: LOAD } } });
  });

const overflow = (page: Page) =>
  page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);

for (const width of [1280, 1900]) {
  test(`the Triggers page lays out its load view at ${width}px`, async ({ page }) => {
    await answer(page);
    await page.setViewportSize({ width, height: 1000 });
    await page.goto("/admin/scheduled-tasks");
    const view = page.getByTestId("trigger-load");
    await expect(view.getByTestId("trigger-load-triggers")).toBeVisible({ timeout: 90_000 });
    await expect(
      page.getByTestId("trigger-load-trigger-hourly-revenue-rollup-for-every-region-and-currency"),
    ).toContainText("2.0 h");
    await expect(page.getByTestId("trigger-load-run-waited-nightly-purge")).toContainText(
      "1.1 min",
    );
    await view.scrollIntoViewIfNeeded();
    for (const list of ["trigger-load-triggers", "trigger-load-owners", "trigger-load-runs"]) {
      const wider = await page
        .getByTestId(list)
        .evaluate((el) => el.scrollWidth - el.parentElement!.clientWidth);
      expect(wider, `${list} wider than its room`).toBeLessThanOrEqual(1);
    }
    expect(await overflow(page), "page wider than the window").toBeLessThanOrEqual(0);
    const shot = await view.screenshot();
    if (process.env.PROVISA_E2E_RENDER_DIR)
      writeFileSync(`${process.env.PROVISA_E2E_RENDER_DIR}/trigger-load-${width}.png`, shot);
    await test.info().attach(`trigger-load-${width}.png`, { body: shot, contentType: "image/png" });
  });
}
