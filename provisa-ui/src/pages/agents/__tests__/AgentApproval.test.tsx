// Copyright (c) 2026 Kenneth Stott
// Canary: e25b7d90-4c1a-4f86-9b3e-0d68a7f1c542
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2471: a person gives, edits and withdraws in their own words what an agent may do without
// asking, answers what it left for them, and sees what it did.

import { afterEach, beforeEach, expect, it, vi } from "vitest";
import type { AgentApprovalState, AgentOwnAction } from "../../../api/agents";
import { fireEvent, render, screen, waitFor, within } from "../../../test-utils/render";
import { AgentApproval } from "../AgentApproval";

const WORDS = "Reorder stock when it is short, up to $100 an order.";
const action = (over: Partial<AgentOwnAction>): AgentOwnAction => ({
  id: "a1",
  at: "2026-12-25T10:00:00Z",
  triggerId: "stock",
  says: "Covered: reorder stock",
  command: "reorder",
  arguments: { item: "ink", cost: 80 },
  statement: null,
  outcome: "succeeded",
  error: null,
  earlier: null,
  withheld: false,
  ...over,
});

let held: AgentApprovalState;
let sent: { method: string; path: string; body: unknown }[];

beforeEach(() => {
  held = { approval: null, actions: [] };
  sent = [];
  vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
    const method = init?.method ?? "GET";
    const body = init?.body ? JSON.parse(init.body as string) : null;
    if (method !== "GET") sent.push({ method, path: String(url), body });
    if (method === "PUT")
      held = {
        ...held,
        approval: { text: body.text, roles: ["buyer"], givenAt: "2026-12-25T09:00:00Z" },
      };
    if (method === "DELETE") held = { ...held, approval: null };
    if (method === "POST") held = { ...held, actions: [] };
    return new Response(JSON.stringify(held), { status: 200 });
  });
});
afterEach(() => vi.unstubAllGlobals());

const open = async () => {
  render(<AgentApproval name="stock_desk" busy={false} />);
  fireEvent.click(screen.getByTestId("agent-approval-open"));
  return screen.findByTestId("agent-approval");
};

it("keeps an approval in the person's words, edits it and withdraws it", async () => {
  const panel = await open();
  expect(within(panel).getByText(/You have approved nothing/)).toBeTruthy();
  const text = screen.getByTestId("agent-approval-text");
  // Nothing said yet: Approve keeps nothing and says the words are needed.
  fireEvent.click(screen.getByTestId("agent-approval-save"));
  expect(await within(panel).findByText("Required")).toBeTruthy();
  expect(sent).toEqual([]);
  fireEvent.change(text, { target: { value: WORDS } });
  fireEvent.click(screen.getByTestId("agent-approval-save"));
  expect(await screen.findByText(/Acts for you as buyer/)).toBeTruthy();
  expect(sent[0]).toEqual({
    method: "PUT",
    path: "/admin/agents/stock_desk/approval",
    body: { text: WORDS },
  });
  expect(text).toHaveProperty("value", WORDS);
  fireEvent.click(screen.getByTestId("agent-approval-withdraw"));
  expect(await screen.findByText(/You have approved nothing/)).toBeTruthy();
  expect(text).toHaveProperty("value", "");
});

it("has a waiting question's change made when the person says so", async () => {
  held.actions = [
    action({ id: "q1", outcome: "waiting", says: "Reorder ink for $900?" }),
    action({ earlier: { rows: [{ id: 7, status: "open" }], total_rows: 1 } }),
  ];
  await open();
  const waiting = await screen.findByTestId("agent-waiting");
  expect(within(waiting).getByText("Reorder ink for $900?")).toBeTruthy();
  const done = screen.getByTestId("agent-done");
  expect(within(done).getByText("Covered: reorder stock")).toBeTruthy();
  expect(within(done).getByText('{"id":7,"status":"open"}')).toBeTruthy();
  fireEvent.click(screen.getByTestId("agent-question-run"));
  await waitFor(() => expect(screen.queryByTestId("agent-waiting")).toBeNull());
  expect(sent).toEqual([
    { method: "POST", path: "/admin/agents/stock_desk/questions/q1", body: { run: true } },
  ]);
});

it("shows nothing an action kept to a role that no longer reads what it read", async () => {
  // Review 4 N2-bis: its words, statement, arguments and error came back to any role.
  held.actions = [
    action({ withheld: true, says: null, arguments: null, outcome: "said", command: null }),
  ];
  await open();
  const withheld = await screen.findByTestId("agent-withheld-a1");
  expect(withheld.textContent).toBe(
    "What it said and did is not shown: your role no longer reads what it read.",
  );
  expect(screen.queryByText("null")).toBeNull();
});

it("offers no Do it for a waiting question that is withheld", async () => {
  held.actions = [action({ outcome: "waiting", withheld: true, says: null, arguments: null })];
  await open();
  await screen.findByTestId("agent-withheld-a1");
  expect(screen.queryByTestId("agent-question-run")).toBeNull();
  expect(screen.getByTestId("agent-question-dismiss")).toBeTruthy();
});

it("offers to do nothing for a question that names no change", async () => {
  held.actions = [
    action({ outcome: "waiting", says: "Which supplier?", command: null, arguments: null }),
  ];
  await open();
  expect(await screen.findByText("Which supplier?")).toBeTruthy();
  expect(screen.queryByTestId("agent-question-run")).toBeNull();
  expect(screen.getByTestId("agent-question-dismiss")).toBeTruthy();
});
