// Copyright (c) 2026 Kenneth Stott
// Canary: 0b03ee4d-e943-473b-a926-b56ac8044fc8
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written

// REQ-1937: the SQL explorer's results grid filters each column by its type. A numeric column
// REQ-2427 (issue 469): a record in a result is columns named by their path, each with its filter,
// sort and grouping, and no cell reads [object Object].

import { test, expect } from "./coverage";
import { runSqlOnPage } from "./source-to-query-helpers";

test("a contact record is columns of its email and phone", async ({ page }) => {
  await runSqlOnPage(page, "SELECT * FROM shelter.employees");
  const grid = page.locator(".sql-results-table");
  for (const column of ["contact.email", "contact.phone"]) {
    await expect(page.getByTestId(`results-sort-${column}`)).toBeVisible();
    await expect(page.getByTestId(`results-filter-${column}`)).toBeVisible();
  }
  await expect(grid).not.toContainText("[object Object]");
  await page.getByTestId("results-filter-contact.email").fill("@");
  await expect(page.getByTestId("filter-chip-contact.email")).toBeVisible();
  await expect(grid.locator("tbody tr").first()).toContainText("@");
});
