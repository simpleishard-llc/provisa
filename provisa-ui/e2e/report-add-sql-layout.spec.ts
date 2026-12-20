// Copyright (c) 2026 Kenneth Stott
// Canary: 837d0351-de5c-4e19-b52a-a1689d75c3e5
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277 (maintainer 2026-12-20): Admin > Reports > Add report, at 1280 and at 1900 wide. Its
// SQL is the app's SQL editor with the shared SQL Explorer button beside it, inside the panel,
// and nothing pushes the page wider than the window.

import { writeFileSync } from "node:fs";
import type { Page } from "@playwright/test";
import { test, expect } from "./coverage";

test.describe.configure({ timeout: 240_000 });

const overflow = (page: Page) =>
  page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);

for (const width of [1280, 1900]) {
  test(`Add report lays out its SQL editor and Explorer button at ${width}px`, async ({ page }) => {
    await page.setViewportSize({ width, height: 1000 });
    await page.goto("/admin/reports");
    await page.getByTestId("add-report-btn").click({ timeout: 90_000 });
    const form = page.getByTestId("report-add-form");
    const editor = form.getByTestId("report-sql-input");
    await expect(editor).toBeVisible();
    await expect(editor.locator(".cm-content")).toBeVisible();
    await expect(form.locator("textarea")).toHaveCount(0);
    await expect(form.getByTestId("report-sql-explorer")).toBeVisible();
    const wider = await form.evaluate((el) => el.scrollWidth - el.clientWidth);
    expect(wider, "form wider than its panel").toBeLessThanOrEqual(1);
    expect(await overflow(page), "page wider than the window").toBeLessThanOrEqual(0);
    const shot = await form.screenshot();
    if (process.env.PROVISA_E2E_RENDER_DIR)
      writeFileSync(`${process.env.PROVISA_E2E_RENDER_DIR}/report-add-sql-${width}.png`, shot);
    await test
      .info()
      .attach(`report-add-sql-${width}.png`, { body: shot, contentType: "image/png" });
  });
}
