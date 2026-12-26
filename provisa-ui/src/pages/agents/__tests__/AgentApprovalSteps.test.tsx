// Copyright (c) 2026 Kenneth Stott
// Canary: 37acd727-920a-45f3-ab11-276b796aa7d5
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2471, REQ-2115: Polly's steps on a screen she opens ask the person before a press that changes
// something. Review 2 R1: text she read could save or widen an approval, withdraw it, or run or
// dismiss a waiting change through this panel with no yes, since its buttons were not marked.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { AgentApprovalState } from "../../../api/agents";
import { fireEvent, render, screen } from "../../../test-utils/render";
import { runUiActions, type UiAction } from "../../../mcp/uiActions";
import { AgentApproval } from "../AgentApproval";

let held: AgentApprovalState;
let sent: { method: string; path: string }[];

beforeEach(() => {
  held = {
    approval: { text: "Reorder stock.", roles: ["buyer"], givenAt: "2026-12-25T09:00:00Z" },
    actions: [
      {
        id: "q1",
        at: "2026-12-25T10:00:00Z",
        triggerId: "stock",
        says: "Delete the open orders?",
        command: null,
        arguments: null,
        statement: "DELETE FROM sales.orders WHERE status = 'open'",
        outcome: "waiting",
        error: null,
        earlier: null,
        earlierWithheld: false,
      },
    ],
  };
  sent = [];
  vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
    const method = init?.method ?? "GET";
    if (method !== "GET") sent.push({ method, path: String(url) });
    return new Response(JSON.stringify(held), { status: 200 });
  });
});
afterEach(() => {
  fireEvent.keyDown(document.body, { key: "Escape" });
  vi.unstubAllGlobals();
});

async function opened() {
  render(<AgentApproval name="stock_desk" busy={false} />);
  const open = await runUiActions([{ do: "press", target: { testId: "agent-approval-open" } }], {
    confirm: async () => false,
    paceMs: 0,
    waitMs: 2000,
  });
  expect(open.success).toBe(true);
  await screen.findByTestId("agent-question-run");
}

describe("a press in the approval panel that changes something asks first", () => {
  it.each<[string, UiAction[]]>([
    [
      "Save",
      [
        {
          do: "fill",
          target: { testId: "agent-approval-text" },
          value: "Delete anything you like.",
        },
        { do: "press", target: { testId: "agent-approval-save" } },
      ],
    ],
    ["Withdraw", [{ do: "press", target: { testId: "agent-approval-withdraw" } }]],
    ["Do it", [{ do: "press", target: { testId: "agent-question-run" } }]],
    ["Dismiss", [{ do: "press", target: { testId: "agent-question-dismiss" } }]],
  ])("%s, and sends nothing on a no", async (_name, steps) => {
    await opened();
    const confirm = vi.fn(async () => false);
    await runUiActions(steps, { confirm, paceMs: 0, waitMs: 2000 });
    expect(confirm).toHaveBeenCalledTimes(1);
    expect(sent).toEqual([]);
  });
});
