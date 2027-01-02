// Copyright (c) 2026 SimpleIsHard LLC
// Canary: 4c7a1e93-6b25-4d80-a3f9-8e2d5b0c7a16
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2281 (amended 2026-12-03): the Entities page has the Entities, Alias review, Found names (REQ-2282)
// and Settings tabs (rule 11 retires Relationship types and Review, with the review's thresholds;
// REQ-2459 (8) retires Map, whose place the ERD's Entities view takes), and its Settings tab lays
// out at 1280 and 1900 wide, with nothing pushing the page wider than the window.

import { test, expect } from "./coverage";

test.describe.configure({ timeout: 180_000 });

for (const width of [1280, 1900]) {
  test(`the Settings tab lays out at ${width}px`, async ({ page }, testInfo) => {
    await page.route(
      (url) => url.pathname === "/admin/entities",
      (route) => route.fulfill({ json: { can_create: true, entities: [] } }),
    );
    await page.route(
      (url) => url.pathname === "/admin/entity-text/status",
      (route) => route.fulfill({ json: { line: "Text scan: idle", items: [], can_scan: false } }),
    );
    await page.route(
      (url) => url.pathname === "/admin/entity-text/settings",
      (route) =>
        route.fulfill({
          json: {
            types: [],
            placement: "server",
            budget: 200,
            interval_minutes: 5,
            entities: [],
            can_edit: false,
          },
        }),
    );
    await page.setViewportSize({ width, height: 1100 });
    await page.goto("/context/entities?tab=settings");
    await expect(page.getByTestId("entities-settings")).toBeVisible({ timeout: 90_000 });
    const tabs = page.getByTestId("entities-tabs").getByRole("tab");
    await expect(tabs).toHaveCount(4);
    expect(
      await tabs.evaluateAll((els) => els.map((el) => el.getAttribute("data-testid"))),
    ).toEqual([
      "entities-tab-entities",
      "entities-tab-aliases",
      "entities-tab-names",
      "entities-tab-settings",
    ]);
    await expect(page.getByTestId("entities-tab-map")).toHaveCount(0);
    await expect(page.getByTestId("entities-tab-types")).toHaveCount(0);
    await expect(page.getByTestId("entities-tab-review")).toHaveCount(0);
    await expect(page.getByTestId("entity-thresholds-auto")).toHaveCount(0);
    await testInfo.attach(`entity-settings-${width}.png`, {
      body: await page.screenshot({ fullPage: true }),
      contentType: "image/png",
    });
    const overflow = await page.evaluate(
      () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
    );
    expect(overflow, "page wider than the window").toBeLessThanOrEqual(0);
  });
}
