// Copyright (c) 2026 Kenneth Stott
// Canary: 8caf4901-0f64-4898-8229-223f5131dcde
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2506's scenario on the demo's own model, at 1280 and 1900 wide: pets and employees, which no
// approved relationship joins directly, are selected on the SQL page's Canvas; the route between
// them is listed, previewed and added, and the statement it writes runs.

import { test, expect } from "./coverage";
import { typeSql } from "./source-to-query-helpers";

const LOOSE = "select pets.name from pet_store.pets cross join shelter.employees";

// The first statement on a source starts its connector; the run below waits up to 120 s for it.
test.setTimeout(240000);

for (const width of [1280, 1900]) {
  test(`How do these connect at ${width}px`, async ({ page }, testInfo) => {
    const shot = async (name: string) =>
      testInfo.attach(`sql-canvas-${name}-${width}.png`, {
        body: await page.screenshot({ path: testInfo.outputPath(`${name}-${width}.png`) }),
        contentType: "image/png",
      });
    await page.setViewportSize({ width, height: 900 });
    await page.goto("/sql");
    await page.waitForSelector(".cm-content", { timeout: 30000 });
    await typeSql(page, LOOSE);
    const tabs = page.getByTestId("sql-page-top-tabs");
    await tabs.getByText("canvas", { exact: true }).click();

    const card = (alias: string) => page.getByTestId(`canvas-table-card-${alias}`);
    await expect(card("employees").getByTestId("canvas-table-card-not-connected")).toBeVisible();
    for (const alias of ["pets", "employees"])
      await card(alias)
        .getByTestId("canvas-table-card-name")
        .click({ modifiers: ["Shift"] });
    await page.getByTestId("join-canvas-ask-connect").click();
    const route = page
      .getByTestId(/^connect-route-\d+$/)
      .filter({ hasText: "pets → animal_breeds → assignments → employees" })
      .first();
    await expect(route).toContainText("through animal_breeds and assignments");
    await route.hover();
    await expect(page.getByTestId("canvas-preview-animal_breeds")).toBeVisible();
    await shot("preview");

    const editor = page.locator(".cm-content").first();
    await tabs.getByText("sql", { exact: true }).click();
    await expect(editor).toHaveText(LOOSE, { useInnerText: true });
    await tabs.getByText("canvas", { exact: true }).click();

    await route.getByRole("button", { name: "Add these tables" }).click();
    await expect(card("animal_breeds")).toBeVisible();
    await expect(card("assignments")).toBeVisible();
    await expect(page.getByTestId("canvas-table-card-not-connected")).toHaveCount(0);
    await shot("added");
    await tabs.getByText("sql", { exact: true }).click();
    await expect(editor).toContainText("LEFT JOIN shelter.employees ON");
    expect((await editor.innerText()).match(/LEFT JOIN/g)).toHaveLength(3);
    // The statement the Canvas wrote answers with rows: a LEFT JOIN keeps every pet.
    await page.getByTestId("sql-run").click();
    const answered = page.getByTestId("download-csv-btn").or(page.getByTestId("sql-results-error"));
    await expect(answered).toBeVisible({ timeout: 120000 });
    await expect(page.getByTestId("sql-results-error")).toHaveCount(0);
    expect(await page.locator(".sql-results-table tbody tr").count()).toBeGreaterThan(0);

    await tabs.getByText("canvas", { exact: true }).click();
    // Ticked once the statement says so: the server writes the joins, and the tick is read from them.
    await page.getByTestId("join-canvas-only-matches").click();
    await expect(page.getByTestId("join-canvas-only-matches")).toBeChecked();
    await tabs.getByText("sql", { exact: true }).click();
    await expect(editor).not.toContainText("LEFT JOIN");
    expect((await editor.innerText()).match(/\bJOIN\b/g)).toHaveLength(3);
  });
}
