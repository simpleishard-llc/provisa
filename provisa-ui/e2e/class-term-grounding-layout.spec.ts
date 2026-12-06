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
// naming the columns that block it -- with nothing pushing the page wider than the window.

import { test, expect, type Page } from "./coverage";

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
      route.fulfill({ response, json: tables.map((t) => answer(refs, t)) });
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
  await page.getByTestId("glossary-edit-btn").click();
  await expect(page.getByTestId("glossary-edit-form")).toBeVisible();
}

for (const width of [1280, 1900]) {
  test(`Grounded in tables names the columns blocking it at ${width}px`, async ({
    page,
  }, testInfo) => {
    await editTermWithColumns(page, width, (refs, t) => ({
      ...t,
      groundable: false,
      blocking: refs.slice(0, 2).map((r) => ({ table_id: r.table_id, column_name: r.column_name })),
      unread: 0,
    }));
    const select = page.getByTestId("glossary-grounded-tables-select");
    await expect(select).toBeDisabled();
    const hint = page.locator(`[id="${await select.getAttribute("aria-describedby")}"]`);
    await expect(hint).toContainText("not the table's key or a reference to it");
    await select.scrollIntoViewIfNeeded();
    await page.screenshot({ path: testInfo.outputPath(`class-term-blocked-${width}.png`) });
    expect(await overflow(page), "the editor is wider than the window").toBeLessThanOrEqual(0);
  });

  test(`Grounded in tables offers a table the term's columns all refer to at ${width}px`, async ({
    page,
  }, testInfo) => {
    let first = true;
    await editTermWithColumns(page, width, (refs, t) => {
      const offered = first && t.keyed === true;
      if (offered) first = false;
      return offered
        ? { ...t, groundable: true, blocking: [], unread: 0 }
        : {
            ...t,
            groundable: false,
            blocking: refs.slice(0, 1).map((r) => ({
              table_id: r.table_id,
              column_name: r.column_name,
            })),
            unread: 0,
          };
    });
    const select = page.getByTestId("glossary-grounded-tables-select");
    await expect(select).toBeEnabled();
    await select.scrollIntoViewIfNeeded();
    await select.click();
    await expect(page.getByText("not the table's key or a reference to it").first()).toBeVisible();
    await page.screenshot({ path: testInfo.outputPath(`class-term-offered-${width}.png`) });
    expect(await overflow(page), "the editor is wider than the window").toBeLessThanOrEqual(0);
  });
}
