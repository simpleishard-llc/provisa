// Copyright (c) 2026 SimpleIsHard LLC
// Canary: 7327e3ce-4557-476d-97f4-d6f734f2b775
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2281 (amended 2026-12-24, ONE CANONICAL MDM TABLE, AND EVERY EXTERNAL MDM IS MAPPED INTO IT):
// the MDM mapping mark is in a table's API section, explained there, and a save of a table without
// the canonical columns is refused, naming them; the section lays out at 1280 and 1900 wide, in the
// read view and the editor, with nothing pushing the page wider.

import type { Page, TestInfo } from "@playwright/test";
import { test, expect } from "./coverage";
import { openListRowDetail, openTablesPage, clickHeadAction } from "./source-to-query-helpers";

test.describe.configure({ timeout: 240_000 });

test.beforeEach(async ({ page }) => {
  // Demo mode auto-starts the guided tour in a fresh profile, which navigates away from /tables.
  await page.addInitScript(() => localStorage.setItem("provisa_tour_seen", "true"));
});

async function openPetsQuery(page: Page) {
  await openTablesPage(page);
  const petsRow = page
    .locator("tr")
    .filter({ hasText: "pet-store-sqlite" })
    .filter({ hasText: "pets" })
    .first();
  await petsRow.waitFor({ timeout: 15000 });
  await openListRowDetail(petsRow);
  await page.getByTestId("table-section-query").click();
}

async function noOverflow(page: Page, testInfo: TestInfo, shot: string) {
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
  test(`a table without the canonical columns cannot be marked as an MDM mapping at ${width}`, async ({
    page,
  }, testInfo) => {
    await page.setViewportSize({ width, height: 1100 });
    await openPetsQuery(page);
    await expect(page.getByTestId("table-read-mdm-mapping")).toContainText("No");
    await noOverflow(page, testInfo, `mdm-mapping-read-${width}.png`);

    await clickHeadAction(page.getByTestId("table-read-view-edit").first(), 10000);
    await page.getByTestId("table-edit-save").waitFor({ timeout: 15000 });
    await page.getByTestId("table-section-query").click();
    const help = page.getByRole("img", { name: /Integrating an external MDM/ });
    await help.click();
    await expect(page.getByTestId("field-help-docs")).toBeVisible();
    await noOverflow(page, testInfo, `mdm-mapping-help-${width}.png`);
    await help.press("Escape");
    await expect(page.getByTestId("field-help-docs")).toBeHidden();
    const mark = page.getByTestId("table-mdm-mapping");
    await mark.click();
    await expect(mark).toBeChecked();
    await noOverflow(page, testInfo, `mdm-mapping-edit-${width}.png`);

    await page.getByTestId("table-edit-save").click();
    await expect(
      page.getByText(/cannot be an MDM mapping: it has no column entity, master_id/).first(),
    ).toBeVisible({ timeout: 45_000 });
    await noOverflow(page, testInfo, `mdm-mapping-refused-${width}.png`);
  });
}
