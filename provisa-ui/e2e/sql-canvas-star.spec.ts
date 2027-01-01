// Copyright (c) 2026 Kenneth Stott
// Canary: ce9edcbb-3a2f-4bfd-b78d-dbd799bd9acf
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2429 (https://github.com/simpleishard-llc/provisa/issues/453), on the demo's own model at
// 1280 and 1900 wide: SELECT * is drawn with every column ticked; a column unticked is alone left
// out, and a table's All columns clears that table alone. The statement each leaves runs.

import { test, expect } from "./coverage";
import { typeSql } from "./source-to-query-helpers";

const STAR = "select * from pet_store.pets cross join shelter.employees limit 5";

// The first statement on a source starts its connector; the run below waits up to 120 s for it.
test.setTimeout(240000);

for (const width of [1280, 1900]) {
  test(`SELECT * is ticked on the Canvas at ${width}px`, async ({ page }, testInfo) => {
    await page.setViewportSize({ width, height: 900 });
    await page.goto("/sql");
    await page.waitForSelector(".cm-content", { timeout: 30000 });
    await typeSql(page, STAR);
    const tabs = page.getByTestId("sql-page-top-tabs");
    const show = (view: "sql" | "canvas") => tabs.getByText(view, { exact: true }).click();
    const card = (alias: string) => page.getByTestId(`canvas-table-card-${alias}`);
    const all = (alias: string) => card(alias).getByTestId("canvas-table-card-all");
    const column = (alias: string, name: string) => card(alias).locator(`[data-col="${name}"]`);
    /** How many of a table's columns its card says are selected, and how many it has. */
    const counted = async (alias: string) =>
      ((await all(alias).innerText()).match(/\d+/g) ?? []).map(Number);

    await show("canvas");
    await expect(all("pets")).toBeVisible();
    const [, pets] = await counted("pets");
    const [, employees] = await counted("employees");
    expect(pets).toBeGreaterThan(1);
    await expect.poll(() => counted("pets")).toEqual([pets, pets]);
    await expect.poll(() => counted("employees")).toEqual([employees, employees]);
    await testInfo.attach(`sql-canvas-star-${width}.png`, {
      body: await page.screenshot(),
      contentType: "image/png",
    });

    await column("pets", "name").click();
    await expect.poll(() => counted("pets")).toEqual([pets - 1, pets]);
    await expect(column("pets", "name")).toHaveAttribute("aria-checked", "false");
    expect(await counted("employees")).toEqual([employees, employees]);

    // Partly ticked, it ticks the rest; ticked in full, it clears the table and no other.
    await all("pets").click();
    await expect.poll(() => counted("pets")).toEqual([pets, pets]);
    await all("pets").click();
    await expect.poll(() => counted("pets")).toEqual([0, pets]);
    expect(await counted("employees")).toEqual([employees, employees]);
    await testInfo.attach(`sql-canvas-star-cleared-${width}.png`, {
      body: await page.screenshot(),
      contentType: "image/png",
    });

    await show("sql");
    await expect(page.locator(".cm-content").first()).toHaveText(
      "select employees.* from pet_store.pets cross join shelter.employees limit 5",
      { useInnerText: true },
    );
    await page.getByTestId("sql-run").click();
    const answered = page.getByTestId("download-csv-btn").or(page.getByTestId("sql-results-error"));
    await expect(answered).toBeVisible({ timeout: 120000 });
    await expect(page.getByTestId("sql-results-error")).toHaveCount(0);
    expect(await page.locator(".sql-results-table tbody tr").count()).toBeGreaterThan(0);
  });
}
