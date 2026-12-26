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
import { answerWith } from "./askYourData";

// REQ-2427's scenario: an example chip asked, its answer as a chart of 5 bars with a Table switch,
// how it was answered beside it, and the generated SQL with Copy and Open in SQL. Only the model's
// answer is stubbed (CI runs no model), in the shape tests/integration/test_nl_how_answered_e2e.py
// reads from a live job.

const QUESTION = "Top 5 products by revenue, last 30 days";
const SQL = "SELECT products.name, SUM(orders.amount) AS revenue FROM sales.orders";
const PRODUCTS = ["Desk", "Chair", "Lamp", "Shelf", "Rug"];

for (const width of [1280, 1900]) {
  test(`an example chip is answered first, and says how, at ${width}px`, async ({
    page,
  }, testInfo) => {
    const shot = async (name: string) => {
      await testInfo.attach(`${name}-${width}.png`, {
        body: await page.screenshot(),
        contentType: "image/png",
      });
      const over = await page.evaluate(
        () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
      );
      expect.soft(over, "page wider than the window").toBeLessThanOrEqual(0);
    };
    const result = {
      columns: ["name", "revenue"],
      rows: PRODUCTS.map((name, i) => ({ name, revenue: 500 - i * 80 })),
    };
    await answerWith(page, {
      ...result,
      queries: { sql: { query: SQL, error: null, result } },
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
          rows: 5,
        },
        row_security: {
          roles: ["analyst"],
          applied: true,
          tables: [{ table: "orders", rule: null }],
        },
      },
    });
    await page.route(
      (url) => url.pathname === "/query/nl/examples",
      (route) => route.fulfill({ json: { examples: [QUESTION] } }),
    );
    await page.setViewportSize({ width, height: 1000 });
    await page.goto("/nl"); // the old address leads to the agent's page
    await expect(page).toHaveURL(/\/agents\/ask_your_data$/);
    await expect(page.getByRole("button", { name: QUESTION })).toBeVisible();
    await shot("ask-empty");
    const asked = page.waitForRequest(
      (r) => new URL(r.url()).pathname === "/admin/mcp/chat" && r.method() === "POST",
    );
    await page.getByRole("button", { name: QUESTION }).click();
    const body = (await asked).postDataJSON();
    expect(body.agent).toBe("ask_your_data");
    expect(body.messages.at(-1).content).toBe(QUESTION);

    const card = page.getByTestId("agent-result-answer");
    await expect(card.getByTestId("nl-answer-bar")).toHaveCount(5);
    await expect(card.getByTestId("agent-answer-view").getByText("Table")).toBeVisible();

    const how = page.getByTestId("agent-explanation");
    await expect(how).toContainText("revenue: What orders bring in, before refunds."); // REQ-2473
    await expect(how).toContainText("orders and products");
    await expect(how).toContainText("orders.product_id = products.id");
    await expect(how).toContainText("5 rows of the answer");
    await expect(how).toContainText("Row rules for analyst apply to orders");
    await shot("ask-answered");
    // Beside the answer, not under it.
    const [answerBox, howBox] = [
      await card.getByTestId("nl-answer-chart").boundingBox(),
      await how.boundingBox(),
    ];
    expect(howBox!.x).toBeGreaterThanOrEqual(answerBox!.x + answerBox!.width);

    await card.getByTestId("agent-answer-view").getByText("Table").click();
    await expect(card.getByRole("cell", { name: "Desk" })).toBeVisible();

    await page.getByTestId("agent-query-tab-sql").click();
    await expect(page.getByTestId("agent-query-sql")).toContainText("SUM(orders.amount)");
    await expect(page.getByTestId("agent-copy-sql")).toBeVisible();
    await expect(page.getByTestId("agent-open-sql")).toBeVisible();
    await shot("ask-queries");

    // The same conversation, seen as a chat: the whole answer inline.
    await page.getByTestId("agent-view").getByText(/^Chat/).click();
    const update = page.getByTestId("agent-update");
    await expect(update).toHaveCount(1);
    await expect(page.getByTestId("chat-steps")).toHaveText([/generate_explore_queries/]);
    await expect(update.getByTestId("agent-query-sql")).toContainText("SUM(orders.amount)");
    // A second question goes on from the first, each with its own steps and answer.
    await page.getByTestId("agent-chat").getByRole("textbox").fill("only the desks");
    await page.getByTestId("agent-chat").getByRole("textbox").press("Enter");
    await expect(update).toHaveCount(2);
    await expect(page.getByTestId("chat-steps")).toHaveText([
      /generate_explore_queries.*update_results/,
      /generate_explore_queries.*update_results/,
    ]);
    await shot("ask-chat");
  });
}
