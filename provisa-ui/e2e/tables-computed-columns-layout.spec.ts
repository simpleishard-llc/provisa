// Copyright (c) 2026 Kenneth Stott
// Canary: 77e7a809-ea26-4d2f-9d0a-adc7386b87df
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2378: a computed column added on a table's Columns section is saved, listed beside the
// table's own columns (marked computed, with its expression), and the section lays out at 1280
// and 1900 wide, in the read view and the editor, with nothing pushing the page wider.

import type { Page, TestInfo } from "@playwright/test";
import { test, expect } from "./coverage";
import { openListRowDetail, openTablesPage } from "./source-to-query-helpers";

const NAME = "e2e_species_breed";
const EXPRESSION = "species || ' ' || breed_name";
// The save's completion signal is the editor closing (see tables-role-ttl.spec.ts for the measure).
const SAVE_CEILING_MS = 45_000;

test.describe.configure({ timeout: 240_000 });

test.beforeEach(async ({ page }) => {
  // Demo mode auto-starts the guided tour in a fresh profile, which navigates away from /tables.
  await page.addInitScript(() => localStorage.setItem("provisa_tour_seen", "true"));
});

async function openPetsColumns(page: Page) {
  await openTablesPage(page);
  const petsRow = page
    .locator("tr")
    .filter({ hasText: "pet-store-sqlite" })
    .filter({ hasText: "pets" })
    .first();
  await petsRow.waitFor({ timeout: 15000 });
  await openListRowDetail(petsRow);
  await page.getByTestId("table-section-columns").click();
  await page.getByTestId("table-section-columns-panel").waitFor({ timeout: 15000 });
}

async function edit(page: Page) {
  const editBtn = page.getByTestId("table-read-view-edit").first();
  await editBtn.waitFor({ timeout: 10000 });
  await editBtn.click();
  await page.getByTestId("table-edit-save").waitFor({ timeout: 15000 });
  await page.getByTestId("table-section-columns").click();
}

async function save(page: Page) {
  const saveBtn = page.getByTestId("table-edit-save");
  await saveBtn.click();
  await expect(saveBtn).toBeHidden({ timeout: SAVE_CEILING_MS });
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

/** Removes the computed column from the shared demo table, if an earlier attempt left it. */
async function removeIfThere(page: Page) {
  await openPetsColumns(page);
  if ((await page.getByTestId(`computed-column-${NAME}`).count()) === 0) return;
  await edit(page);
  await page.getByTestId(`computed-column-remove-${NAME}`).click();
  await save(page);
}

test("a computed column is saved and its Columns section lays out at 1280 and 1900", async ({
  page,
}, testInfo) => {
  await page.setViewportSize({ width: 1280, height: 1100 });
  await removeIfThere(page);
  try {
    await openPetsColumns(page);
    await edit(page);
    await page.getByTestId("computed-column-add").click();
    await page.getByTestId("computed-column-name").fill(NAME);
    const editor = page.getByTestId("computed-column-expression").locator(".cm-content");
    await editor.click();
    await editor.fill(EXPRESSION);
    await page.getByTestId("computed-column-apply").click();
    await expect(page.getByTestId(`computed-column-${NAME}`)).toContainText(EXPRESSION);
    await save(page);

    for (const width of [1280, 1900]) {
      await page.setViewportSize({ width, height: 1100 });
      await openPetsColumns(page);
      const row = page.getByTestId(`computed-column-${NAME}`);
      await expect(row).toContainText(EXPRESSION);
      await expect(row.getByTestId("computed-badge")).toBeVisible();
      await noOverflow(page, testInfo, `computed-columns-read-${width}.png`);
      await edit(page);
      await expect(page.getByTestId(`computed-column-edit-${NAME}`)).toBeVisible();
      await noOverflow(page, testInfo, `computed-columns-edit-${width}.png`);
      await page.getByTestId(`computed-column-edit-${NAME}`).click();
      await expect(page.getByTestId("computed-column-dialog")).toBeVisible();
      await noOverflow(page, testInfo, `computed-columns-dialog-${width}.png`);
      await page.keyboard.press("Escape");
      await page.getByTestId("table-edit-cancel").click();
    }
  } finally {
    await page.setViewportSize({ width: 1280, height: 1100 });
    await removeIfThere(page);
  }
});
