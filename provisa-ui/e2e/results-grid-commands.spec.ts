// Copyright (c) 2026 Kenneth Stott
// Canary: 5d2e8f14-a63b-4c97-8e1d-0b7f4c26a953
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { test, expect } from "./coverage";
import { runSqlOnPage } from "./source-to-query-helpers";

// REQ-2431's scenario: with rows loaded, hovering the SQL results grid or tabbing into it shows
// Copy, Download CSV and Download XLSX as icon buttons over its top-right corner, each with a
// tooltip, and no toolbar row holds them.

const COMMANDS = [
  ["copy-results-btn", "Copy"],
  ["download-csv-btn", "Download CSV"],
  ["download-xlsx-btn", "Download XLSX"],
] as const;

test("the results grid's commands float over it on hover and on focus", async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 900 });
  const rows = await runSqlOnPage(page, "SELECT id, name FROM pet_store.pets ORDER BY id");
  expect(rows.length).toBeGreaterThan(0);

  const bar = page.getByRole("toolbar", { name: "Results commands" });
  const shown = () => bar.evaluate((el) => getComputedStyle(el).opacity);
  const table = page.locator(".sql-results-table");
  await page.mouse.move(1, 1);
  await expect.poll(shown).toBe("0");

  // Hovered: shown, over the grid's top-right corner.
  await table.locator("tbody tr").first().hover();
  await expect.poll(shown).toBe("1");
  const [barBox, gridBox] = [await bar.boundingBox(), await table.boundingBox()];
  expect(barBox!.y).toBeLessThan(gridBox!.y + 40);
  expect(barBox!.x + barBox!.width).toBeGreaterThan(gridBox!.x + gridBox!.width - 40);

  for (const [testId, name] of COMMANDS) {
    const button = bar.getByTestId(testId);
    await expect(button).toHaveAccessibleName(name);
    await button.hover();
    await expect(page.getByRole("tooltip").filter({ hasText: name })).toBeVisible();
  }
  // No toolbar row holds them.
  for (const [testId] of COMMANDS)
    await expect(page.getByTestId("results-grid-head").getByTestId(testId)).toHaveCount(0);

  // Not hovered, focus inside the grid: shown.
  await page.mouse.move(1, 1);
  await expect.poll(shown).toBe("0");
  await table.locator("thead .th-filter input").first().focus();
  await expect.poll(shown).toBe("1");
});
