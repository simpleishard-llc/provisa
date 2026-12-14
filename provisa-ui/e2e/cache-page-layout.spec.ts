// Copyright (c) 2026 SimpleIsHard LLC
// Canary: d2fa57e5-0158-40c1-91f9-2dd91a0c06bc
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2399: the Cache page lays out at 1280 and 1900 wide, in English and in Dutch, whose labels are
// longer: every statistic's card is the same height, each value and label on one line, and the
// materialized views' list stays inside the page's gutter. Measured from bounding boxes; the cache's
// statistics and the views are the route's answer.

import type { Page, Route } from "@playwright/test";
import { test, expect } from "./coverage";

test.describe.configure({ timeout: 180_000 });

const MV = {
  __typename: "MVType",
  enabled: true,
  versionLogOf: null,
  allowedLateness: null,
};

const ANSWERS: Record<string, unknown> = {
  CacheStats: {
    cacheStats: {
      __typename: "CacheStatsType",
      totalKeys: 5120,
      hitCount: 84210,
      missCount: 9120,
      storeType: "redis",
      usedMemoryBytes: 361758720,
      maxMemoryBytes: 402653184,
      evictedKeys: 0,
      skippedWrites: 1284,
      expiredKeys: 733,
      connectedClients: 12,
      opsPerSec: 412,
    },
  },
  MaterializeStoreInfo: {
    materializeStoreInfo: {
      __typename: "MaterializeStoreInfoType",
      engineName: "duckdb",
      storeRef: "duckdb:///data/materialize.duckdb",
      mvCount: 2,
      instanceLocalStore: false,
    },
  },
  MVList: {
    mvList: [
      {
        ...MV,
        id: "view-views.monthly_revenue_by_region",
        sourceTables: ["orders", "order_line_items"],
        targetTable: "mv_views__monthly_revenue_by_region",
        refreshInterval: 300,
        status: "fresh",
        lastRefreshAt: 1765500000,
        rowCount: 4810,
        lastError: null,
      },
      {
        ...MV,
        id: "view-views.support_load",
        sourceTables: ["customer_support_ticket_interactions"],
        targetTable: "mv_views__support_load",
        refreshInterval: 3600,
        status: "stale",
        lastRefreshAt: null,
        rowCount: null,
        lastError: "relation customer_support_ticket_interactions does not exist",
      },
    ],
  },
};

async function openCachePage(page: Page, width: number) {
  await page.route("**/admin/graphql", async (route: Route) => {
    const op = (route.request().postDataJSON() as { operationName?: string } | null)?.operationName;
    if (op !== undefined && op in ANSWERS) return route.fulfill({ json: { data: ANSWERS[op] } });
    return route.continue();
  });
  await page.setViewportSize({ width, height: 900 });
  await page.goto("/admin/cache");
}

for (const { locale, skipped } of [
  { locale: "en-US", skipped: "Skipped (no room)" },
  { locale: "nl-NL", skipped: "Overgeslagen (geen ruimte)" },
]) {
  test.describe(`the Cache page in ${locale}`, () => {
    test.use({ locale });

    for (const width of [1280, 1900]) {
      test(`lays out at ${width}px`, async ({ page }, testInfo) => {
        await openCachePage(page, width);
        const cards = page.getByTestId("stat-card");
        await expect(cards.filter({ hasText: skipped })).toContainText("1284", {
          timeout: 90_000,
        });
        await expect(cards).toHaveCount(12);
        await testInfo.attach(`cache-response-${locale}-${width}.png`, {
          body: await page.screenshot(),
          contentType: "image/png",
        });
        // Each card's value and label, by the lines its text takes.
        const drawn = await cards.evaluateAll((all) =>
          all.map((card) => ({
            text: (card as HTMLElement).innerText.replace(/\s+/g, " "),
            height: Math.round(card.getBoundingClientRect().height),
            lines: [...card.children].map((part) => {
              const text = document.createRange();
              text.selectNodeContents(part);
              return new Set([...text.getClientRects()].map((r) => Math.round(r.top))).size;
            }),
          })),
        );
        for (const card of drawn) expect(card.lines, card.text).toEqual([1, 1]);
        expect(new Set(drawn.map((c) => c.height)).size, JSON.stringify(drawn)).toBe(1);
      });

      test(`keeps the materialized views' list in the gutter at ${width}px`, async ({
        page,
      }, testInfo) => {
        await openCachePage(page, width);
        await page.getByTestId("cache-tab-materialized").click({ timeout: 90_000 });
        await expect(page.getByTestId("mv-refresh-btn-view-views.support_load")).toBeVisible();
        await testInfo.attach(`cache-materialized-${locale}-${width}.png`, {
          body: await page.screenshot(),
          contentType: "image/png",
        });
        const drawn = await page.evaluate(() => {
          // What is drawn of the list: its box, cut by any box around it that scrolls.
          const table = document.querySelector("[data-list-table]")!;
          let list = table.getBoundingClientRect().right;
          for (let at = table.parentElement; at !== null; at = at.parentElement)
            if (getComputedStyle(at).overflowX !== "visible")
              list = Math.min(list, at.getBoundingClientRect().right);
          const cards = [...document.querySelectorAll("[data-testid='stat-card']")];
          return {
            list,
            cards: Math.max(...cards.map((c) => c.getBoundingClientRect().right)),
            overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
          };
        });
        expect(drawn.list, "the list's right edge").toBeLessThanOrEqual(drawn.cards + 0.5);
        expect(drawn.overflow, "page wider than the window").toBeLessThanOrEqual(0);
      });
    }
  });
}
