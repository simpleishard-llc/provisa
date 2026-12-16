// Copyright (c) 2026 Kenneth Stott
// Canary: 2bc243f5-2c70-4698-b84f-adb4798717f1
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277 (amended 2026-12-16, DIALOGS AND POLLY): a form dialog never closes on a click outside
// it, and Polly's panel and her approval prompts sit above any open dialog. The new-entity dialog
// (Make an entity, on a term's panel on the Ontology page) is opened and typed in; Polly is clicked
// into, typed in, and asked for a change, whose approval prompt is answered; the dialog is still
// open with what was typed. The term's groundings and the chat stream are the routes' answers.

import type { Page } from "@playwright/test";
import { test, expect } from "./coverage";

test.describe.configure({ timeout: 180_000 });

const SHOTS = process.env.PROVISA_RENDER_DIR;

/** The term's groundings: one alias column, read with a separator the test retypes. */
const GROUNDINGS = (termId: number) => ({
  term_id: termId,
  entity: null,
  can_create: true,
  hidden_groundings: 0,
  kinds: [{ id: "email_address", label: "Email address", numeric: false }],
  groundings: [
    {
      term_id: termId,
      term_name: "party",
      domain_id: "crm",
      table_id: 1,
      table_name: "customers",
      column_name: "aka",
      data_type: "varchar",
      integer: false,
      text: true,
      role: "alias",
      key_space: null,
      separator: ";",
      text_array: false,
      suggested: { role: "name", key_space: null },
      source: true,
      not_a_source: null,
      references: null,
    },
  ],
});

async function routes(page: Page) {
  await page.route(/\/admin\/glossary\/terms\/\d+$/, async (route) => {
    if (route.request().method() !== "GET") return route.continue();
    const response = await route.fetch();
    const body = await response.json();
    await route.fulfill({ response, json: { ...body, entity: null, can_make_entity: true } });
  });
  await page.route(/\/admin\/entities\/terms\/\d+\/groundings$/, (route) => {
    const termId = Number(route.request().url().split("/").at(-2));
    return route.fulfill({ json: GROUNDINGS(termId) });
  });
  // Polly proposes a change, which asks the user first; the turn after the answer closes.
  await page.route("**/admin/mcp/chat/status", (route) =>
    route.fulfill({ json: { configured: true, reason: "" } }),
  );
  let turn = 0;
  await page.route("**/admin/mcp/chat", (route) => {
    turn += 1;
    const call = {
      id: "c1",
      name: "admin_mutation",
      input: {
        mutation: 'mutation { createSource(input: {id: "polly_e2e", type: "files"}) { success } }',
        summary: "Create the source polly_e2e.",
      },
    };
    const events =
      turn === 1
        ? [
            {
              type: "awaiting_client_tools",
              assistant_content: [{ type: "tool_use", ...call }],
              server_tool_results: [],
              pending: [call],
            },
            { type: "done" },
          ]
        : [{ type: "text", text: "Left it." }, { type: "done" }];
    const body = events.map((e) => `data: ${JSON.stringify(e)}\n\n`).join("");
    return route.fulfill({ status: 200, contentType: "text/event-stream", body });
  });
}

for (const width of [1280, 1900]) {
  test(`Polly works above an open form dialog, which keeps its input at ${width}px`, async ({
    page,
  }, testInfo) => {
    await routes(page);
    await page.setViewportSize({ width, height: 900 });
    await page.goto("/context/ontology?panel=terms");
    const first = page.locator("[data-testid^='glossary-item-']").first();
    await expect(first).toBeVisible({ timeout: 90_000 });
    await first.click();
    await expect(page.getByTestId("glossary-panel-actions")).toBeVisible();

    // Polly is open beside the page; then the new-entity dialog opens and is typed in.
    await page.getByTestId("chat-panel-toggle").click();
    const chat = page.getByTestId("chat-panel");
    await expect(chat).toBeVisible();
    await page.getByTestId("term-make-entity").click();
    const form = page.getByTestId("term-entity-form");
    await expect(form).toBeVisible();
    const separator = page.getByTestId("term-entity-separator-1.aka");
    await separator.fill("|");

    // A click on the dialog's overlay, outside it, does not close a form dialog.
    await page.mouse.click(8, Math.round(900 / 2));
    await expect(form).toBeVisible();
    await expect(separator).toHaveValue("|");

    // Polly takes a click, focus and typing while the dialog is open.
    const box = chat.getByPlaceholder("Ask me a question, or tell me what to do.");
    await box.click();
    await expect(box).toBeFocused();
    await page.keyboard.type("Create the polly_e2e source");
    await expect(box).toHaveValue("Create the polly_e2e source");
    await expect(form).toBeVisible();

    // Her approval prompt opens above everything and is answered.
    await page.getByTestId("chat-panel-send").click();
    const detail = page.getByTestId("chat-confirm-detail");
    await expect(detail).toBeVisible({ timeout: 30_000 });
    if (SHOTS) await page.screenshot({ path: `${SHOTS}/polly-above-dialog-${width}.png` });
    await testInfo.attach(`polly-above-dialog-${width}.png`, {
      body: await page.screenshot({ fullPage: false }),
      contentType: "image/png",
    });
    await page
      .getByRole("dialog")
      .filter({ has: detail })
      .getByRole("button", { name: /cancel/i })
      .click();
    await expect(detail).toHaveCount(0);
    await expect(chat.getByText("Left it.")).toBeVisible({ timeout: 30_000 });

    // The dialog is still open with what was typed in it.
    await expect(form).toBeVisible();
    await expect(separator).toHaveValue("|");
    await testInfo.attach(`dialog-kept-${width}.png`, {
      body: await page.screenshot({ fullPage: false }),
      contentType: "image/png",
    });
    const overflow = await page.evaluate(
      () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
    );
    expect(overflow, "page wider than the window").toBeLessThanOrEqual(0);
  });
}
