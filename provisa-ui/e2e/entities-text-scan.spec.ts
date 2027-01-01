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
// entity with its handling and the entity it also resolves against -- at 1280x800 and at 1900x1080,
// with nothing pushing the page wider than the window, and the last type and Save reached by
// scrolling the page (the tab was clipped at the window's bottom).

import type { Locator, Page } from "@playwright/test";
import { test, expect } from "./coverage";

test.describe.configure({ timeout: 180_000 });

/** Wheel over the page until ``target`` is in the window: what a user does to reach it. A
 * programmatic scrollIntoView would also move a clipped (overflow: hidden) box, a wheel does not. */
async function wheelTo(page: Page, target: Locator, width: number, height: number) {
  await page.mouse.move(width / 2, height / 2);
  await expect(async () => {
    await page.mouse.wheel(0, 200);
    await expect(target).toBeInViewport({ timeout: 500 });
  }).toPass({ timeout: 20_000 });
}

for (const [width, height] of [
  [1280, 800],
  [1900, 1080],
]) {
  test(`the text scanning setting lays out at ${width}px`, async ({ page }, testInfo) => {
    await page.setViewportSize({ width, height });
    await page.goto("/context/entities?tab=settings");
    await expect(page.getByTestId("entities-page")).toBeVisible({ timeout: 90_000 });
    await expect(page.getByTestId("text-scan-status")).toBeVisible({ timeout: 60_000 });
    const form = page.getByTestId("text-scan-settings");
    await expect(form).toBeVisible({ timeout: 60_000 });
    await expect(page.getByTestId("text-scan-handling-organization")).toHaveValue("Add");
    await expect(page.getByTestId("text-scan-resolve-organization")).toBeVisible();
    await expect(form.getByText("Organization", { exact: true })).toBeVisible();
    await expect(page.getByTestId("text-scan-budget")).toBeVisible();
    await testInfo.attach(`entities-text-scan-${width}.png`, {
      body: await page.screenshot({ fullPage: false }),
      contentType: "image/png",
    });
    const overflow = await page.evaluate(
      () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
    );
    expect(overflow, "page wider than the window").toBeLessThanOrEqual(0);
    await wheelTo(page, page.getByTestId("text-scan-type-language"), width, height);
    await wheelTo(page, page.getByTestId("text-scan-save"), width, height);
  });
}
