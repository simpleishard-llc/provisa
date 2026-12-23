// Copyright (c) 2026 SimpleIsHard LLC
// Canary: 502c834b-d989-4f0a-ba4b-6e29eeeec0e9
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2141 (amended 2026-12-05, "a term with row-reference columns can be grounded in a table"):
// at 1280 and 1900 wide, the term editor's Grounded in tables field follows the class-tables
// answer -- offered when a table can be the term's Class, and otherwise disabled with help text
// naming the columns that block it -- with nothing pushing the page wider than the window. Amended
// 2026-12-07: the term's own attribute columns no longer block a pick; picking the table releases
// them in the draft, listed before Save. What still blocks it here is columns outside the reader's
// grants.

import { test, expect, type Page } from "./coverage";
import { clickHeadAction } from "./source-to-query-helpers";

test.describe.configure({ timeout: 180_000 });

async function overflow(page: Page) {
  return page.evaluate(
    () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
  );
}

type Ref = { table_id: number; column_name: string };

/** Opens the editor of a term holding columns, every table's answer rewritten by ``answer``. */
async function editTermWithColumns(
  page: Page,
  width: number,
  answer: (refs: Ref[], table: Record<string, unknown>) => Record<string, unknown>,
) {
  let refs: Ref[] = [];
  // The field says Loading until the class-tables answer is read; on a cold server it is computed
  // in over 5 s, so the editor is returned once it is answered, never before.
  let answered!: () => void;
  const classTables = new Promise<void>((resolve) => (answered = resolve));
  await page.route(
    (url) => /^\/admin\/glossary\/terms\/\d+$/.test(url.pathname),
    async (route) => {
      if (route.request().method() !== "GET") return route.continue();
      const response = await route.fetch();
      const term = await response.json();
      refs = term.refs;
      route.fulfill({ response, json: term });
    },
  );
  await page.route(
    (url) => /^\/admin\/glossary\/terms\/\d+\/class-tables$/.test(url.pathname),
    async (route) => {
      const response = await route.fetch();
      const tables: Record<string, unknown>[] = await response.json();
      await route.fulfill({ response, json: tables.map((t) => answer(refs, t)) });
      answered();
    },
  );
  await page.setViewportSize({ width, height: 900 });
  await page.goto("/context/ontology");
  const listed = await page.request.get("/admin/glossary/terms");
  const terms: { id: number; ref_count: number; table_count: number }[] = await listed.json();
  const held = terms.find((t) => t.ref_count > 0 && t.table_count === 0);
  expect(held, "the demo has a term holding columns").toBeDefined();
  const item = page.getByTestId(`glossary-item-${held?.id}`);
  await expect(item).toBeVisible({ timeout: 90_000 });
  await item.click();
  await clickHeadAction(page.getByTestId("glossary-edit-btn"));
  await expect(page.getByTestId("glossary-edit-form")).toBeVisible();
  await classTables;
}

for (const width of [1280, 1900]) {
  test(`Grounded in tables says what blocks it at ${width}px`, async ({ page }, testInfo) => {
    // Every keyed table held back by columns outside the reader's grants: none is offered.
    await editTermWithColumns(page, width, (_refs, t) => ({
      ...t,
      keyed: true,
      groundable: false,
      blocking: [],
      unread: 2,
    }));
    const select = page.getByTestId("glossary-grounded-tables-select");
    await expect(select).toBeDisabled();
    const hint = page.locator(`[id="${await select.getAttribute("aria-describedby")}"]`);
    await expect(hint).toContainText("not the table's key or a reference to it");
    await select.scrollIntoViewIfNeeded();
    await page.screenshot({ path: testInfo.outputPath(`class-term-blocked-${width}.png`) });
    expect(await overflow(page), "the editor is wider than the window").toBeLessThanOrEqual(0);
  });

  test(`Grounded in tables offers a table held back by the term's columns, releasing them at ${width}px`, async ({
    page,
  }, testInfo) => {
    // REQ-2141 (amended 2026-12-07): a keyed table held back only by the term's attribute columns
    // is offered; picking it releases them, listed before Save.
    await editTermWithColumns(page, width, (refs, t) => ({
      ...t,
      groundable: false,
      blocking: refs.map((r) => ({ table_id: r.table_id, column_name: r.column_name })),
      unread: 0,
    }));
    const select = page.getByTestId("glossary-grounded-tables-select");
    await expect(select).toBeEnabled();
    await select.scrollIntoViewIfNeeded();
    await select.click();
    const releasing = page
      .getByRole("option")
      .filter({ hasText: "Picking it releases these columns from the term" })
      .first();
    await expect(releasing).toBeVisible();
    await releasing.click();
    await expect(page.getByTestId("glossary-released-columns")).toBeVisible();
    await page.screenshot({ path: testInfo.outputPath(`class-term-offered-${width}.png`) });
    expect(await overflow(page), "the editor is wider than the window").toBeLessThanOrEqual(0);
  });
}
