// Copyright (c) 2026 Kenneth Stott
// Canary: 428e3cca-bbc6-43fb-ad22-b863afb1973b
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2282: the embedding of each natural_language column, under the triggers on Admin > Scheduled
// Tasks and on the table's own page, at 1280 and at 1900 wide: nothing is cut and nothing pushes
// the page wider than the window. The columns are the route's answer, one in each state; the pages
// and the table are the harness's own.

import { writeFileSync } from "node:fs";
import type { Page, Route } from "@playwright/test";
import { test, expect } from "./coverage";

test.describe.configure({ timeout: 240_000 });

const FINISHED = {
  __typename: "TextEmbeddingType",
  tableId: 1,
  domainId: "support",
  tableName: "tickets",
  columnName: "description",
  state: "finished",
  texts: 48210,
  embedded: 48198,
  refused: 12,
  perSecond: 41.5,
  secondsLeft: null,
  finishedAt: "2026-12-12T15:04:00+00:00",
  added: 310,
  changed: 42,
  removed: 7,
  model: "text-embedding-3-small",
  service: "openai",
  serviceHost: null,
  error: null,
  canManage: true,
};
const RUNNING = {
  ...FINISHED,
  tableId: 2,
  tableName: "product_reviews",
  columnName: "review_text",
  domainId: "commerce",
  state: "running",
  texts: 1250000,
  embedded: 412000,
  refused: 0,
  perSecond: 180,
  secondsLeft: 4655,
  serviceHost: "embeddings.internal.example",
};
const EMBEDDINGS = [
  FINISHED,
  RUNNING,
  { ...FINISHED, tableId: 3, tableName: "call_notes", columnName: "note", state: "paused" },
  {
    ...FINISHED,
    tableId: 4,
    tableName: "contracts",
    columnName: "clause",
    state: "failed",
    error:
      "The embedding service answered 429 Too Many Requests: the month's quota of this key is used up.",
  },
  {
    ...FINISHED,
    tableId: 5,
    tableName: "import_log",
    columnName: "line",
    state: "no_key",
    texts: null,
    embedded: null,
    refused: null,
    perSecond: null,
    finishedAt: null,
    added: null,
    changed: null,
    removed: null,
    model: null,
    service: null,
  },
];

const answerWith = (page: Page, embeddings: (tableId: number | null) => unknown[]) =>
  page.route("**/admin/graphql", async (route: Route) => {
    const body = route.request().postDataJSON() as {
      operationName?: string;
      variables?: { tableId: number | null };
    } | null;
    if (body?.operationName !== "TextEmbeddings") return route.fallback();
    return route.fulfill({
      json: { data: { textEmbeddings: embeddings(body.variables!.tableId) } },
    });
  });

const overflow = (page: Page) =>
  page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);

for (const width of [1280, 1900]) {
  const keep = async (page: Page, name: string) => {
    const shot = await page.screenshot();
    if (process.env.PROVISA_E2E_RENDER_DIR)
      writeFileSync(`${process.env.PROVISA_E2E_RENDER_DIR}/${name}-${width}.png`, shot);
    await test.info().attach(`${name}-${width}.png`, { body: shot, contentType: "image/png" });
  };

  test(`Scheduled Tasks lists each embedded column at ${width}px`, async ({ page }) => {
    await answerWith(page, () => EMBEDDINGS);
    await page.setViewportSize({ width, height: 1000 });
    await page.goto("/admin/scheduled-tasks");
    const list = page.getByTestId("text-embeddings-list");
    await expect(list).toBeVisible({ timeout: 90_000 });
    const running = page.getByTestId("text-embedding-row-product_reviews.review_text");
    await expect(running).toContainText("412,000 of 1,250,000 texts");
    await expect(running).toContainText("180 a second, about 1 hour left");
    await expect(page.getByTestId("text-embedding-problem-contracts.clause")).toContainText(
      "429 Too Many Requests",
    );
    await page.getByTestId("text-embeddings").scrollIntoViewIfNeeded();
    // Every column is inside the window: the list is no wider than the room it has.
    const wider = await list.evaluate((el) => el.scrollWidth - el.parentElement!.clientWidth);
    expect(wider, "list wider than its room").toBeLessThanOrEqual(1);
    // Each row's actions are inside the window.
    for (const button of await list.getByRole("button", { name: /^(Run|Pause|Resume) / }).all()) {
      const box = (await button.boundingBox())!;
      expect(box.x + box.width).toBeLessThanOrEqual(width);
    }
    expect(await overflow(page), "page wider than the window").toBeLessThanOrEqual(0);
    await keep(page, "scheduled-tasks");
  });

  test(`a table's page says where its embedding stands at ${width}px`, async ({ page }) => {
    await answerWith(page, (tableId) => [{ ...RUNNING, tableId }]);
    await page.setViewportSize({ width, height: 1000 });
    await page.goto("/tables?open=pet-store-sqlite.pets");
    await page.waitForURL(/[?&]table=\d+/, { timeout: 90_000 });
    await page.getByTestId("table-section-load").click({ timeout: 30_000 });
    const line = page.getByTestId("table-embedding-review_text");
    await expect(line).toContainText("412,000 of 1,250,000 texts", { timeout: 90_000 });
    await line.scrollIntoViewIfNeeded();
    expect(await overflow(page), "page wider than the window").toBeLessThanOrEqual(0);
    await keep(page, "table-page");
  });
}
