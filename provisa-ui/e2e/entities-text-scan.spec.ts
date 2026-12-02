// Copyright (c) 2026 Kenneth Stott
// Canary: 6d2b8f4a-3c7e-4a1d-b9e5-8f0c2a6d4b17
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2282 (amended 2026-12-02), REQ-2281 (amended 2026-12-01): the Entities page's Settings tab --
// the text scanner's status line, and each type the statistical model detects as a built-in text
// entity with its handling and the entity it also resolves against -- at 1280 and at 1900 wide,
// with nothing pushing the page wider than the window.

import { test, expect } from "./coverage";

test.describe.configure({ timeout: 180_000 });

for (const width of [1280, 1900]) {
  test(`the text scanning setting lays out at ${width}px`, async ({ page }, testInfo) => {
    await page.setViewportSize({ width, height: 900 });
    await page.goto("/context/entities?tab=settings");
    await expect(page.getByTestId("entities-page")).toBeVisible({ timeout: 90_000 });
    await expect(page.getByTestId("text-scan-status")).toBeVisible({ timeout: 60_000 });
    const form = page.getByTestId("text-scan-settings");
    await expect(form).toBeVisible({ timeout: 60_000 });
    await expect(page.getByTestId("text-scan-handling-organization")).toHaveValue("Add");
    await expect(page.getByTestId("text-scan-resolve-organization")).toBeVisible();
    await expect(page.getByText("Organization (from text)")).toBeVisible();
    await expect(page.getByTestId("text-scan-budget")).toBeVisible();
    await testInfo.attach(`entities-text-scan-${width}.png`, {
      body: await page.screenshot({ fullPage: false }),
      contentType: "image/png",
    });
    const overflow = await page.evaluate(
      () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
    );
    expect(overflow, "page wider than the window").toBeLessThanOrEqual(0);
  });
}
