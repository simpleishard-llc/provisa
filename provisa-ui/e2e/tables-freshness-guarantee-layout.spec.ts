// Copyright (c) 2026 Kenneth Stott
// Canary: 8c27c0f1-85c7-4322-bf2f-fe207a4cabe8
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-860: a table's own freshness guarantee, chosen beside its cache TTL: it follows the source's
// until set, is saved, and the Load section lays out at 1280 and 1900 wide, edited and read.

import type { Page, TestInfo } from "@playwright/test";
import { test, expect } from "./coverage";
import { openListRowDetail, openTablesPage, clickHeadAction } from "./source-to-query-helpers";

test.describe.configure({ timeout: 240_000 });

test.beforeEach(async ({ page }) => {
  await page.addInitScript(() => localStorage.setItem("provisa_tour_seen", "true"));
});

async function openLoad(page: Page, editing: boolean) {
  await openTablesPage(page);
  const row = page
    .locator("tr")
    .filter({ hasText: "pet-store-sqlite" })
    .filter({ hasText: "pets" })
    .first();
  await row.waitFor({ timeout: 15000 });
  await openListRowDetail(row);
  if (editing) {
    await clickHeadAction(page.getByTestId("table-read-view-edit").first(), 10000);
    await page.getByTestId("table-edit-save").waitFor({ timeout: 15000 });
  }
  await page.getByTestId("table-section-load").click();
}

async function fits(page: Page, testInfo: TestInfo, shot: string) {
  await testInfo.attach(shot, {
    body: await page.screenshot({ fullPage: true }),
    contentType: "image/png",
  });
  const overflow = await page.evaluate(
    () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
  );
  expect(overflow, "page wider than the window").toBeLessThanOrEqual(0);
}

for (const width of [1280, 1900]) {
  test(`a table's freshness guarantee is chosen and read at ${width}px`, async ({
    page,
  }, testInfo) => {
    await page.setViewportSize({ width, height: 1000 });
    await openLoad(page, true);
    const field = page.getByTestId("table-freshness-guarantee-select");
    await field.scrollIntoViewIfNeeded();
    const asSource = await field.inputValue();
    await fits(page, testInfo, `guarantee-edit-${width}.png`);
    await field.click();
    const options = page.getByRole("option");
    await expect(options).toHaveCount(3);
    const off = await options.nth(2).innerText();
    await options.nth(2).click();
    await expect(field).toHaveValue(off);
    const save = page.getByTestId("table-edit-save");
    await save.click();
    await expect(save).toBeHidden({ timeout: 45_000 });

    await openLoad(page, false);
    await fits(page, testInfo, `guarantee-read-${width}.png`);

    // Left as it was: the table is every spec's.
    await openLoad(page, true);
    await expect(field).toHaveValue(off);
    await field.click();
    await options.nth(0).click();
    await expect(field).toHaveValue(asSource);
    await save.click();
    await expect(save).toBeHidden({ timeout: 45_000 });
  });
}
