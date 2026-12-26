// Copyright (c) 2026 Kenneth Stott
// Canary: 94aad39a-77e7-499f-a6bf-f8edef71569c
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { test, expect } from "./coverage";

// REQ-2427's scenario: an example chip asked, its answer as a chart of 5 bars with a Table switch,
// how it was answered beside it, and the generated SQL with Copy and Open in SQL. Only the model's
// answer is stubbed (CI runs no model), in the shape tests/integration/test_nl_how_answered_e2e.py
// reads from a live job.

const QUESTION = "Top 5 products by revenue, last 30 days";
const SQL = "SELECT products.name, SUM(orders.amount) AS revenue FROM sales.orders";
const PRODUCTS = ["Desk", "Chair", "Lamp", "Shelf", "Rug"];

test("an example chip is answered first, and says how", async ({ page }) => {
  const branch = {
    target: "sql",
    query: SQL,
    result: {
      columns: ["name", "revenue"],
      rows: PRODUCTS.map((name, i) => ({ name, revenue: 500 - i * 80 })),
    },
    error: null,
    elapsed_ms: 343,
    route: "engine",
    how: {
      tables: ["orders", "products"],
      joins: [
        {
          left: { table: "orders", column: "product_id" },
          right: { table: "products", column: "id" },
        },
      ],
      terms: [
        {
          name: "revenue",
          status: "approved",
          definition: "What orders bring in, before refunds.",
          same_as: ["turnover"],
          narrower: [],
          tables: ["orders"],
        },
      ],
      by_name_only: false,
      model_input: {
        tables_named: 14,
        tables_described: 2,
        attempts: 1,
        run_errors: 0,
        terms: 1,
        passages: 0,
      },
      row_security: {
        roles: ["analyst"],
        applied: true,
        tables: [{ table: "orders", rule: null }],
      },
    },
  };
  await page.route(
    (url) => url.pathname === "/query/nl",
    (route) =>
      route.request().method() === "POST"
        ? route.fulfill({ json: { job_id: "how" } })
        : route.fallback(),
  );
  await page.route(
    (url) => url.pathname === "/query/nl/how/stream",
    (route) =>
      route.fulfill({
        contentType: "text/event-stream",
        body:
          `event: branch\ndata: ${JSON.stringify(branch)}\n\n` +
          `event: done\ndata: ${JSON.stringify({ state: "complete" })}\n\n`,
      }),
  );
  await page.route(
    (url) => url.pathname === "/query/nl/examples",
    (route) => route.fulfill({ json: { examples: [QUESTION] } }),
  );
  await page.setViewportSize({ width: 1280, height: 900 });
  await page.goto("/nl");
  const asked = page.waitForRequest(
    (r) => new URL(r.url()).pathname === "/query/nl" && r.method() === "POST",
  );
  await page.getByRole("button", { name: QUESTION }).click();
  expect((await asked).postDataJSON().q).toBe(QUESTION);

  const card = page.getByTestId("nl-answer");
  await expect(card.getByTestId("nl-answer-bar")).toHaveCount(5);
  await expect(card.getByTestId("nl-answer-view").getByText("Table")).toBeVisible();

  const how = card.getByRole("complementary", { name: "How this was answered" });
  await expect(how).toContainText("revenue: What orders bring in, before refunds."); // REQ-2473
  await expect(how).toContainText("orders and products");
  await expect(how).toContainText("orders.product_id = products.id");
  await expect(how).toContainText("No row data");
  await expect(how).toContainText("Row rules for analyst apply to orders");
  // Beside the answer, not under it.
  const [answerBox, howBox] = [
    await card.getByTestId("nl-answer-chart").boundingBox(),
    await how.boundingBox(),
  ];
  expect(howBox!.x).toBeGreaterThanOrEqual(answerBox!.x + answerBox!.width);

  await card.getByTestId("nl-answer-view").getByText("Table").click();
  await expect(card.getByRole("cell", { name: "Desk" })).toBeVisible();

  await page.getByTestId("nl-tab-sql").click();
  await expect(page.getByTestId("nl-branch-panel-sql")).toContainText("SUM(orders.amount)");
  await expect(page.getByTestId("nl-copy-button-sql")).toBeVisible();
  await expect(page.getByTestId("nl-open-button-sql")).toBeVisible();
});
