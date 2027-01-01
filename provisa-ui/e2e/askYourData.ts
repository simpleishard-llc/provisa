// Copyright (c) 2026 Kenneth Stott
// Canary: 6e295a7f-591d-4121-81fa-0203461cd49d
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// Ask your data (REQ-2465), its page the server's own. Only the model's turn is answered here, in
// the shape of provisa/api/mcp/chat.py's events: CI runs no model.

import type { Page } from "./coverage";

export interface Answer {
  columns: string[];
  rows: Record<string, unknown>[];
  /** What the generator's step says beside its rows (provisa/api/search_commands.py). */
  queries: Record<string, { query: string | null; error: string | null; result: unknown }>;
  how: Record<string, unknown> | null;
}

export async function answerWith(page: Page, answer: Answer): Promise<void> {
  // Every turn's calls have ids of their own, as a model's do.
  let turn = 0;
  const step = (id: string, name: string) => [
    { type: "tool_use", id, name, input: {} },
    { type: "tool_result", id, name, is_error: false },
  ];
  const events = (call: string) => [
    ...step(call, "generate_explore_queries"),
    {
      type: "made",
      call,
      queries: answer.queries,
      how: answer.how,
      elapsed_ms: 343,
      route: "engine",
    },
    {
      type: "results",
      version: {
        shows: "What was asked",
        changed: "Everything is new",
        at: new Date().toISOString(),
        results: {
          answer: {
            type: "rows",
            columns: answer.columns,
            value: answer.rows,
            made_by: {
              call,
              tool: "generate_explore_queries",
              statement: "",
              command: null,
              total_rows: answer.rows.length,
              truncated: false,
            },
          },
          summary: { type: "text", value: "What the rows say." },
        },
        now: null,
      },
    },
    ...step(`${call}-shown`, "update_results"),
    { type: "text", text: "Answered." },
    { type: "done" },
  ];
  await page.route("**/admin/mcp/chat/status*", (route) =>
    route.fulfill({ json: { configured: true, reason: "" } }),
  );
  await page.route("**/admin/mcp/chat", (route) =>
    route.fulfill({
      contentType: "text/event-stream",
      body: events(`c${++turn}`)
        .map((e) => `data: ${JSON.stringify(e)}\n\n`)
        .join(""),
    }),
  );
}
