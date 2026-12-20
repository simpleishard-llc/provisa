// Copyright (c) 2026 Kenneth Stott
// Canary: ee74c6b6-fbab-4377-81f1-4f98e2767dc2
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1161 (amended 2026-12-20, a bad query shows no lineage): drawn at 1280 and 1900 wide. The
// statement the Lineage page opens with traces in the default demo and draws its graph; a statement
// Statement Lineage refuses shows why and no graph. The refusal is the server's own answer to a
// statement naming a relation the model does not hold.

import { test, expect, type Page } from "./coverage";

test.describe.configure({ timeout: 180_000 });

async function noWiderThanTheWindow(page: Page): Promise<void> {
  const overflow = await page.evaluate(
    () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
  );
  expect(overflow, "page wider than the window").toBeLessThanOrEqual(0);
}

for (const width of [1280, 1900]) {
  test(`the opening statement traces and draws its graph at ${width}px`, async ({
    page,
  }, testInfo) => {
    await page.setViewportSize({ width, height: 900 });
    await page.goto("/lineage");
    await page.getByTestId("lineage-build").click({ timeout: 90_000 });
    await expect(page.getByTestId("lineage-dag")).toBeVisible({ timeout: 90_000 });
    await expect(page.getByTestId("lineage-error")).toHaveCount(0);
    await testInfo.attach(`lineage-opening-${width}.png`, {
      body: await page.screenshot(),
      contentType: "image/png",
    });
    await noWiderThanTheWindow(page);
  });

  test(`a refused statement shows why and no graph at ${width}px`, async ({ page }, testInfo) => {
    await page.setViewportSize({ width, height: 900 });
    const sql = "SELECT o.id FROM orders o";
    await page.goto(`/lineage?sql=${encodeURIComponent(sql)}`);
    const refusal = page.getByTestId("lineage-error");
    await expect(refusal).toContainText("the model holds no relation orders", { timeout: 90_000 });
    await expect(page.getByTestId("lineage-dag")).toHaveCount(0);
    await expect(page.getByTestId("lineage-empty")).toHaveCount(0);
    await testInfo.attach(`lineage-refused-${width}.png`, {
      body: await page.screenshot(),
      contentType: "image/png",
    });
    await noWiderThanTheWindow(page);
  });
}
