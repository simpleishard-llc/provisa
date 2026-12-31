// Copyright (c) 2026 Kenneth Stott
// Canary: b76237ad-4c4f-407c-810c-087861299603
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// https://github.com/simpleishard-llc/provisa/issues/466 (REQ-1586, REQ-2506, REQ-2429), on the
// demo's own model at 1280 and 1900 wide: pets and vets are related through pet_visits, so vets
// dropped beside pets brings pet_visits with it, joined on both its keys; a renamed column is
// ticked on its own row. The statement the Canvas wrote runs; pets.id = vets.id is refused.

import { test, expect } from "./coverage";
import { typeSql } from "./source-to-query-helpers";

const RENAMED =
  "select p.id as pet_id, p.name as pet_name, upper(p.name) as loud from pet_store.pets p";
const DIRECT = "select p.name from pet_store.pets p join pet_store.vets v on p.id = v.id";

// The first statement on a source starts its connector; the run below waits up to 120 s for it.
test.setTimeout(240000);

for (const width of [1280, 1900]) {
  test(`vets dropped beside pets at ${width}px`, async ({ page }, testInfo) => {
    const shot = (name: string) =>
      page.screenshot({ path: testInfo.outputPath(`${name}-${width}.png`) });
    await page.setViewportSize({ width, height: 900 });
    await page.goto("/sql");
    await page.waitForSelector(".cm-content", { timeout: 30000 });
    await typeSql(page, RENAMED);
    const tabs = page.getByTestId("sql-page-top-tabs");
    const show = (view: "sql" | "canvas") => tabs.getByText(view, { exact: true }).click();
    const card = (alias: string) => page.getByTestId(`canvas-table-card-${alias}`);

    await show("canvas");
    const id = card("p").locator('[data-col="id"]');
    await expect(id).toHaveAttribute("aria-checked", "true");
    await expect(id.getByTestId("canvas-table-card-col-as")).toHaveText("as pet_id");
    await expect(card("p").getByTestId("canvas-table-card-expression")).toHaveCount(1);
    await expect(card("p").getByTestId("canvas-table-card-all")).toContainText("(2 of ");
    await shot("renamed");

    const domain = page.getByTestId("schema-domain-pet-store");
    const vets = page.getByTestId("schema-table-vets").first();
    if ((await domain.getAttribute("aria-expanded")) === "false") await domain.click();
    await vets.dragTo(page.getByTestId("join-canvas"), { targetPosition: { x: 620, y: 200 } });
    await expect(card("vets")).toBeVisible();
    await expect(card("pet_visits")).toBeVisible();
    await expect(page.getByTestId("canvas-table-card-not-connected")).toHaveCount(0);
    await shot("dropped");

    await show("sql");
    const editor = page.locator(".cm-content").first();
    await expect(editor).toContainText("pet_visits.pet_id");
    await expect(editor).toContainText("pet_visits.vet_id = vets.id");
    const answered = page.getByTestId("download-csv-btn").or(page.getByTestId("sql-results-error"));
    await page.getByTestId("sql-run").click();
    await expect(answered).toBeVisible({ timeout: 120000 });
    await expect(page.getByTestId("sql-results-error")).toHaveCount(0);
    expect(await page.locator(".sql-results-table tbody tr").count()).toBeGreaterThan(0);

    await typeSql(page, DIRECT);
    await page.getByTestId("sql-run").click();
    await expect(page.getByTestId("sql-results-error")).toContainText("Invalid JOIN", {
      timeout: 120000,
    });
  });
}
