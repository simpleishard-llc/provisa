// Copyright (c) 2026 SimpleIsHard LLC
// Canary: 86055a40-1bc0-440f-b2f2-c2410a8ac722
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2465: an agent's page, drawn at 1280 and 1900 wide from the layout its form saves: the results,
// what a later question changes in them, the conversation, and the form beside its live view. The
// agent, its page and its form are the server's own; only the model's turns are answered here.

import { test, expect, BACKEND_URL, type Page } from "./coverage";

test.describe.configure({ timeout: 180_000 });

const NAME = "layout_desk";

async function noWiderThanTheWindow(page: Page): Promise<void> {
  const overflow = await page.evaluate(
    () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
  );
  expect(overflow, "page wider than the window").toBeLessThanOrEqual(0);
}

const madeBy = {
  tool: "run_sql",
  statement: "SELECT region, amount FROM sales",
  command: null,
  total_rows: 4,
  truncated: false,
};
const version = (shows: string, changed: string, scale: number) => ({
  type: "results",
  version: {
    shows,
    changed,
    at: new Date().toISOString(),
    results: {
      sales: {
        type: "rows",
        columns: ["region", "amount"],
        value: ["north", "south", "east", "west"].map((region, i) => ({
          region,
          amount: (i + 1) * 1200 * scale,
        })),
        made_by: madeBy,
      },
      summary: { type: "text", value: "The **west** sold the most, the north the least." },
    },
    now: { scale },
  },
});
const TURNS = [
  [version("Sales by region, May", "Everything is new", 1), "May was led by the west."],
  [version("Sales by region, May, returns taken off", "Returns are taken off", 0.8), "Done."],
] as const;

for (const width of [1280, 1900]) {
  test(`an agent's page and its form fit at ${width}px`, async ({ page, request }, testInfo) => {
    const shot = async (name: string) => {
      await testInfo.attach(`${name}-${width}.png`, {
        body: await page.screenshot({ fullPage: true }),
        contentType: "image/png",
      });
      await noWiderThanTheWindow(page);
    };
    const headers = { "x-provisa-role": "admin" };
    const roles = await request.get(`${BACKEND_URL}/admin/agent-widgets`, { headers });
    expect(roles.status(), await roles.text()).toBe(200);
    await page.goto("/commands");
    const domain = await page.evaluate(async () => {
      const answer = await fetch("/admin/graphql", {
        method: "POST",
        headers: { "Content-Type": "application/json", "x-provisa-role": "admin" },
        body: JSON.stringify({ query: "{ domains { id } }" }),
      });
      const { data } = (await answer.json()) as { data: { domains: { id: string }[] } };
      return data.domains.map((d) => d.id).filter((id) => id !== "" && id !== "meta")[0];
    });
    const saved = await request.put(`${BACKEND_URL}/admin/agent-definitions/${NAME}`, {
      headers,
      data: {
        domainId: domain,
        roles: ["admin"],
        purpose: "Answers questions about sales, by region and month",
        instructions: "Sales are net of returns.",
        openingMessage: "Ask about **sales** by region, month or product.",
        suggestedQuestions: ["How did May go?", "Which region grew the most?"],
        chatPage: true,
        contract: {
          ask: [
            { name: "question", type: "text", required: true },
            { name: "months", type: "number", default: 1 },
          ],
          results: [
            { name: "sales", type: "rows", description: "Sales by region" },
            { name: "summary", type: "text", description: "What stands out" },
          ],
        },
        settings: [{ name: "currency", type: "text", default: "USD", setter: "person" }],
        views: ["results", "chat"],
        layout: [
          { widget: "guidance", parameters: { text: "Figures are from the sales domain." } },
          { widget: "suggested_questions" },
          { widget: "domains", width: "half" },
          { widget: "setting", width: "half", parameters: { setting: "currency" } },
          { widget: "question_box" },
          { widget: "answer_heading" },
          { widget: "text", parameters: { result: "summary" } },
          { widget: "chart", width: "half", parameters: { result: "sales" } },
          { widget: "table", width: "half", parameters: { result: "sales" } },
          { widget: "queries" },
        ],
      },
    });
    expect(saved.status(), await saved.text()).toBe(200);

    let turn = 0;
    await page.route("**/admin/mcp/chat/status", (route) =>
      route.fulfill({ json: { configured: true, reason: "" } }),
    );
    await page.route("**/admin/mcp/chat", (route) => {
      const [results, text] = TURNS[turn++ % TURNS.length];
      const events = [results, { type: "text", text }, { type: "done" }];
      return route.fulfill({
        contentType: "text/event-stream",
        body: events.map((e) => `data: ${JSON.stringify(e)}\n\n`).join(""),
      });
    });
    await page.setViewportSize({ width, height: 1000 });

    await page.goto("/agents");
    await expect(page.getByTestId(`agent-${NAME}`)).toBeVisible({ timeout: 60_000 });
    await shot("agents");
    await page.getByTestId(`agent-${NAME}-open`).click();
    await expect(page.getByTestId("agent-question")).toBeVisible();
    await shot("agent-empty");

    await page.getByTestId("agent-question").fill("How did May go?");
    await page.getByTestId("agent-ask").click();
    await expect(page.getByTestId("agent-showing")).toContainText("Sales by region, May");
    await shot("agent-results");
    await page.getByTestId("agent-question").fill("Take the returns off");
    await page.getByTestId("agent-ask").click();
    await expect(page.getByTestId("agent-showing")).toContainText("returns taken off");
    await shot("agent-changed");
    await page.getByRole("radio", { name: /^Chat/ }).check({ force: true });
    await expect(page.getByTestId("agent-update")).toHaveCount(2);
    await shot("agent-chat");

    await page.goto(`/commands?command=${encodeURIComponent(`agent:${NAME}`)}`);
    await expect(page.getByTestId("agent-read")).toBeVisible({ timeout: 60_000 });
    await shot("agent-read");
    await page.goto("/agents");
    await page.getByTestId(`agent-${NAME}-edit`).click();
    for (const section of ["command", "instructions", "contract", "page"]) {
      await page.getByTestId(`agent-section-${section}`).click();
      if (section === "page") {
        await expect(page.getByTestId("agent-live-view")).toBeVisible();
      }
      await shot(`form-${section}`);
    }
    const removed = await request.delete(`${BACKEND_URL}/admin/agent-definitions/${NAME}`, {
      headers,
    });
    expect(removed.ok()).toBe(true);
  });
}
