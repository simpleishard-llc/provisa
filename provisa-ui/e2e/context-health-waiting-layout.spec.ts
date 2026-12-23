// Copyright (c) 2026 SimpleIsHard LLC
// Canary: 86055a40-1bc0-440f-b2f2-c2410a8ac722
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2281 rules 7 and 8 (maintainer 2026-12-22): drawn at 1280 and 1900 wide, the Suspicious
// relationships card lists each relationship whose tables' terms are still drafts with its draft
// terms linked, nothing pushing the page wider than the window. The consistency answer is the
// server's own, its waiting list rewritten to hold relationships with draft terms.

import { test, expect, type Page } from "./coverage";

test.describe.configure({ timeout: 180_000 });

async function noWiderThanTheWindow(page: Page): Promise<void> {
  const overflow = await page.evaluate(
    () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
  );
  expect(overflow, "page wider than the window").toBeLessThanOrEqual(0);
}

for (const width of [1280, 1900]) {
  test(`the waiting relationships name their draft terms at ${width}px`, async ({
    page,
  }, testInfo) => {
    await page.route(
      (url) => url.pathname === "/admin/relationships/consistency",
      async (route) => {
        const response = await route.fetch();
        const body = await response.json();
        body.waiting = {
          count: 3,
          relationships: [
            {
              id: "orders-to-shipments",
              terms: [
                { id: 1, name: "Shipment" },
                { id: 2, name: "Carrier" },
              ],
            },
            { id: "customers-to-loyalty-accounts", terms: [{ id: 3, name: "Loyalty account" }] },
          ],
        };
        await route.fulfill({ response, json: body });
      },
    );
    await page.setViewportSize({ width, height: 900 });
    await page.goto("/context/health");
    const card = page.getByTestId("health-relationships");
    await expect(page.getByTestId("health-consistency-waiting-orders-to-shipments")).toBeVisible({
      timeout: 90_000,
    });
    await expect(page.getByTestId("health-consistency-waiting-label")).toHaveText(
      "Table relationships whose tables' terms are still drafts",
    );
    await page.getByTestId("health-consistency-waiting-label").scrollIntoViewIfNeeded();
    await testInfo.attach(`health-waiting-${width}.png`, {
      body: await card.screenshot(),
      contentType: "image/png",
    });
    await noWiderThanTheWindow(page);
  });
}
