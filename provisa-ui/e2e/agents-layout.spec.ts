// Copyright (c) 2026 SimpleIsHard LLC
// Canary: bba5f410-628a-41de-a175-c883acf25e36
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

import type { APIRequestContext, TestInfo } from "@playwright/test";
import { test, expect, BACKEND_URL, type Page } from "./coverage";

test.describe.configure({ timeout: 180_000 });

const NAME = "layout_desk";
const ROLE = "org_admin";
const SYSTEM = new Set(["meta", "ontology", "ops", "entities"]);

async function noWiderThanTheWindow(page: Page): Promise<void> {
  const overflow = await page.evaluate(
    () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
  );
  expect.soft(overflow, "page wider than the window").toBeLessThanOrEqual(0);
}

// A picture as an agent's image result holds one (REQ-2478): four bars on white.
const PICTURE = {
  media_type: "image/svg+xml",
  content: Buffer.from(
    '<svg xmlns="http://www.w3.org/2000/svg" width="800" height="200" fill="#4f46e5">' +
      '<path fill="#fff" d="M0 0h800v200H0z"/>' +
      '<path d="M20 20h150v28H20zM20 64h300v28H20zM20 108h450v28H20zM20 152h600v28H20z"/></svg>',
  ).toString("base64"),
};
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
      picture: { type: "image", value: { ...PICTURE, caption: "amount by region" } },
      summary: { type: "text", value: "The **west** sold the most, the north the least." },
    },
    now: { scale },
  },
});
const TURNS = [
  [version("Sales by region, May", "Everything is new", 1), "May was led by the west."],
  [version("Sales by region, May, returns taken off", "Returns are taken off", 0.8), "Done."],
] as const;

const headers = { "x-provisa-role": ROLE };

const shots = (page: Page, testInfo: TestInfo, width: number) => async (name: string) => {
  await testInfo.attach(`${name}-${width}.png`, {
    body: await page.screenshot({ fullPage: true }),
    contentType: "image/png",
  });
  await noWiderThanTheWindow(page);
};

/** A domain of the demo's own. */
async function domainOf(request: APIRequestContext): Promise<string> {
  const model = await request.post(`${BACKEND_URL}/admin/graphql`, {
    headers,
    data: { query: "{ domains { id } }" },
  });
  expect(model.status(), await model.text()).toBe(200);
  const { data } = (await model.json()) as { data: { domains: { id: string }[] } };
  const domain = data.domains.map((d) => d.id).find((id) => id !== "" && !SYSTEM.has(id));
  if (domain === undefined) throw new Error("the demo has no domain of its own");
  return domain;
}

for (const width of [1280, 1900]) {
  test(`an agent's page and its form fit at ${width}px`, async ({ page, request }, testInfo) => {
    const shot = shots(page, testInfo, width);
    const domain = await domainOf(request);
    const saved = await request.put(`${BACKEND_URL}/admin/agent-definitions/${NAME}`, {
      headers,
      data: {
        domainId: domain,
        roles: [ROLE],
        purpose: "Answers questions about sales, by region and month",
        instructions: "Sales are net of returns.",
        openingMessage: "Ask about **sales** by region, month or product.",
        suggestedQuestions: ["How did May go?", "Which region grew the most?"],
        chatPage: true,
        contract: {
          ask: [{ name: "months", type: "number", default: 1 }],
          results: [
            { name: "sales", type: "rows", description: "Sales by region" },
            { name: "summary", type: "text", description: "What stands out" },
            {
              name: "picture",
              type: "image",
              source: { chart: { result: "sales", category: "region", measure: "amount" } },
            },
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
          { widget: "image", width: "half", parameters: { result: "picture" } },
          { widget: "queries" },
        ],
        hints: { idempotent: true, reachesOutside: false },
      },
    });
    expect(saved.status(), await saved.text()).toBe(200);

    let turn = 0;
    await page.route("**/admin/mcp/chat/status*", (route) =>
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
    // Every action of its header is on the screen, none past the right edge.
    for (const action of ["agent-new-conversation", "agent-edit"]) {
      await expect(page.getByTestId(action)).toBeInViewport({ ratio: 1 });
    }
    await shot("agent-empty");

    await page.getByTestId("agent-question").fill("How did May go?");
    await page.getByTestId("agent-ask").click();
    // Its layout has an answer heading, which says what the results now show.
    await expect(page.getByTestId("agent-answer-shows")).toContainText("Sales by region, May");
    await expect(page.getByRole("img", { name: "amount by region" })).toBeVisible();
    await shot("agent-results");
    // Once there is a conversation its box is the one place to type (REQ-2465).
    await expect(page.getByTestId("agent-question")).toHaveCount(0);
    const prompt = page.getByTestId("agent-conversation").getByRole("textbox");
    await prompt.fill("Take the returns off");
    await prompt.press("Enter");
    await expect(page.getByTestId("agent-answer-shows")).toContainText("returns taken off");
    await shot("agent-changed");
    await page.getByTestId("agent-view").getByText(/^Chat/).click();
    await expect(page.getByTestId("agent-update")).toHaveCount(2);
    await shot("agent-chat");

    // The shipped agent is there to be read, with its page drawn, and copied (REQ-2465).
    await page.goto(`/commands?command=${encodeURIComponent("agent:ask_your_data")}`);
    await expect(page.getByTestId("agent-shipped")).toBeVisible({ timeout: 60_000 });
    await expect(page.getByTestId("agent-edit")).toHaveCount(0);
    await shot("shipped-read");
    for (const section of ["steps", "instructions", "page"]) {
      await page.getByTestId(`agent-section-${section}`).click();
      if (section === "page") {
        await expect(
          page.getByTestId("agent-live-view").getByTestId("agent-question-box"),
        ).toBeVisible();
      }
      await shot(`shipped-read-${section}`);
    }

    await page.goto(`/commands?command=${encodeURIComponent(`agent:${NAME}`)}`);
    await expect(page.getByTestId("agent-read")).toBeVisible({ timeout: 60_000 });
    await shot("agent-read");
    for (const section of ["steps", "instructions", "contract", "page"]) {
      await page.getByTestId(`agent-section-${section}`).click();
      if (section === "page") {
        await expect(
          page.getByTestId("agent-live-view").getByTestId("agent-question-box"),
        ).toBeVisible();
      }
      await shot(`agent-read-${section}`);
    }
    await page.goto("/agents");
    await page.getByTestId(`agent-${NAME}-edit`).click();
    for (const section of ["command", "steps", "instructions", "contract", "page"]) {
      await page.getByTestId(`agent-section-${section}`).click();
      if (section === "page") {
        await expect(page.getByTestId("agent-layout-block-0")).toBeVisible();
        await expect(
          page.getByTestId("agent-live-view").getByTestId("agent-question-box"),
        ).toBeVisible();
      }
      await shot(`form-${section}`);
    }
    // What was read from the server is saved back to it.
    await page.getByTestId("agent-section-command").click();
    await page.getByTestId("agent-purpose").fill("Answers questions about sales");
    await page.getByTestId("agent-save").click();
    // REQ-2478: an agent's purpose is the description it is called by as a command, so saving it
    // rebuilds the model before the save answers.
    await expect(page.getByTestId("agent-read")).toContainText("Answers questions about sales", {
      timeout: 60_000,
    });
    // REQ-2479: a model step names its provider and model, and a fixed plan shows each of its steps.
    await page.route("**/admin/agent-models", (route) =>
      route.fulfill({ json: { providers: ["anthropic", "openai"] } }),
    );
    await page.route("**/admin/agent-models/openai", (route) =>
      route.fulfill({ json: { provider: "openai", models: ["gpt-5.4", "gpt-5.4-mini"] } }),
    );
    await page.getByTestId("agent-edit").click();
    await page.getByTestId("agent-section-steps").click();
    await page.getByTestId("agent-step-0-provider").click();
    await page.getByRole("option", { name: "openai" }).click();
    await page.getByTestId("agent-step-0-model").fill("gpt-5.4-mini");
    await page.keyboard.press("Escape");
    await shot("agent-step-model");
    await page.getByTestId("agent-save").click();
    await expect(page.getByTestId("agent-step-0")).toContainText("openai · gpt-5.4-mini", {
      timeout: 60_000, // the save rebuilds the model first, as above
    });
    await shot("agent-step-model-read");
    const definition = `${BACKEND_URL}/admin/agent-definitions/${NAME}`;
    const {
      name: _name,
      uri: _uri,
      mcpAddress: _mcpAddress,
      ...body
    } = await (await request.get(definition, { headers })).json();
    const plan = [
      {
        name: "sales",
        does: "query",
        sql: "SELECT region, amount FROM sales WHERE month > current_date - $1",
        params: [{ ask: "months" }],
        gives: "sales",
      },
      {
        name: "summary",
        does: "text",
        text: "Over ${months} months the west sold {{sales[region=west].amount}}.",
        gives: "summary",
      },
    ];
    const fixed = await request.put(definition, { headers, data: { ...body, plan } });
    expect(fixed.status(), await fixed.text()).toBe(200);
    await page.goto(`/commands?command=${encodeURIComponent(`agent:${NAME}`)}`);
    await page.getByTestId("agent-section-steps").click();
    await expect(page.getByTestId("agent-step-1")).toBeVisible({ timeout: 60_000 });
    await shot("agent-steps-fixed");
    const removed = await request.delete(definition, { headers });
    expect(removed.ok()).toBe(true);
  });

  test(`a new agent is one whole form, saved once, at ${width}px`, async ({
    page,
    request,
  }, testInfo) => {
    const shot = shots(page, testInfo, width);
    const domain = await domainOf(request);
    const created = `${NAME}_new`;
    // A try that ended before its last step left the agent, and its name would be taken.
    const left = await request.delete(`${BACKEND_URL}/admin/agent-definitions/${created}`, {
      headers,
    });
    expect([200, 404]).toContain(left.status());
    await page.setViewportSize({ width, height: 1000 });
    // It has the whole form from the start (REQ-2465).
    await page.goto(`/commands?command=${encodeURIComponent("agent:ask_your_data")}`);
    await page.getByTestId("command-duplicate-agent").click();
    await page.getByTestId("agent-name").fill(created);
    for (const section of ["command", "steps", "instructions", "contract", "page"]) {
      await page.getByTestId(`agent-section-${section}`).click();
      if (section === "page") await expect(page.getByTestId("agent-live-waiting")).toBeVisible();
      await shot(`new-${section}`);
    }
    // Saved from another tab, it shows what is missing and is not saved.
    await page.getByTestId("agent-save").click();
    await expect(page.getByTestId("agent-domain")).toHaveAttribute("aria-invalid", "true");
    await shot("new-missing");
    await page.getByTestId("agent-domain").click();
    await page.getByRole("option", { name: domain, exact: true }).click();
    await page.getByRole("combobox", { name: /Roles/ }).click();
    await page.getByRole("option", { name: ROLE, exact: true }).click();
    await page.keyboard.press("Escape");
    await page.getByRole("img", { name: /The domain the agent belongs to/ }).hover();
    await expect(page.getByTestId("field-help-docs")).toBeVisible();
    await shot("new-help");
    await page.getByTestId("agent-purpose").fill("Made in one form");
    await page.getByTestId("agent-save").click();
    await expect(page.getByTestId("agent-read")).toContainText("Made in one form", {
      timeout: 60_000, // the save rebuilds the model first, as above
    });
    const dropped = await request.delete(`${BACKEND_URL}/admin/agent-definitions/${created}`, {
      headers,
    });
    expect(dropped.ok()).toBe(true);
  });
}
