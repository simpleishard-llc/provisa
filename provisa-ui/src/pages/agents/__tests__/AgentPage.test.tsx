// Copyright (c) 2026 Kenneth Stott
// Canary: 103cc544-de3f-4e9a-b80c-446210254bf5
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2465: an agent's page. One conversation seen two ways: only an update the agent makes
// changes the results, and each message says what they show.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { Route, Routes } from "react-router-dom";
import type { AgentBlock } from "../../../api/agents";
import { removeStored } from "../../../lib/browserStorage";
import { fireEvent, render, screen, waitFor, within } from "../../../test-utils/render";

// In-memory idb-keyval, where a conversation is kept.
const idb = vi.hoisted(() => new Map<string, unknown>());
vi.mock("idb-keyval", () => ({
  get: vi.fn(async (k: string) => idb.get(k)),
  set: vi.fn(async (k: string, v: unknown) => void idb.set(k, v)),
  del: vi.fn(async (k: string) => void idb.delete(k)),
  keys: vi.fn(async () => [...idb.keys()]),
}));
const auth = vi.hoisted(() => ({ capabilities: ["chat"] as string[] }));
vi.mock("../../../context/AuthContext", async (original) => ({
  ...(await original<typeof import("../../../context/AuthContext")>()),
  useAuth: () => ({
    ...auth,
    loading: false,
    role: { id: "seller" },
    actingRoles: "seller",
    availableRoles: [{ id: "seller" }],
    selectedRole: { id: "seller" },
    selectedRoles: [{ id: "seller" }],
    derivedRoles: [],
    selectedDerivedRoles: [],
    roles: [],
    displayName: "Ada",
  }),
}));

import { AgentPage } from "../../AgentPage";
import { pageKey, viewKey } from "../agentPage";

const OFFER = {
  name: "sales_desk",
  domainId: "sales",
  purpose: "Answers questions about sales",
  domains: ["sales", "returns"],
  commands: [],
  openingMessage: "I know the **sales** figures.",
  suggestedQuestions: ["How did May go?"],
  chatPage: true,
  uri: "provisa://acme/sales/agents/sales_desk",
  mcpAddress: "https://acme/mcp/agents/sales_desk",
  shipped: false,
};
const block = (widget: string, parameters: Record<string, unknown> = {}): AgentBlock => ({
  widget,
  width: "whole",
  parameters,
});
const LAYOUT = [
  block("domains"),
  block("setting", { setting: "limit" }),
  block("question_box", { placeholder: "" }),
  block("table", { result: "sales" }),
  block("text", { result: "summary" }),
];
const SETTING = {
  name: "limit",
  type: "number",
  default: 10,
  options: [],
  setter: "person",
  fixed: false,
  value: 10,
};

let page: Record<string, unknown>;
let status: { configured: boolean; reason: string | null };
let refusal: { code: string; name: string } | null;
let definitions: { name: string }[];
let saved: unknown[];
interface Turn {
  body: Record<string, unknown> & { messages: { role: string; content: unknown }[] };
  answer: (...events: Record<string, unknown>[]) => void;
}
let turns: Turn[];

const json = (body: unknown, code = 200) => new Response(JSON.stringify(body), { status: code });

function answered(url: string, init: RequestInit | undefined): Response | Promise<Response> {
  if (url.endsWith("/admin/mcp/chat/status?agent=sales_desk")) return json(status);
  if (url.endsWith("/admin/agent-definitions")) return json({ agents: definitions });
  if (url.endsWith("/admin/agents/sales_desk"))
    return refusal === null
      ? json(OFFER)
      : json(
          {
            detail: "",
            code: `agents.${refusal.code}`,
            params: { name: refusal.name },
          },
          404,
        );
  if (url.endsWith("/sales_desk/page")) return json(page);
  if (url.endsWith("/sales_desk/widgets/1/rows"))
    return json({
      columns: ["region", "amount"],
      rows: [{ region: "east", amount: 7 }],
      total_rows: 1,
      truncated: false,
      at: "2026-12-25T09:00:00Z",
      statement: null,
    });
  if (url.endsWith("/sales_desk/contract"))
    return json({
      ask: [
        { name: "question", type: "text", required: true, default: null, options: [] },
        { name: "limit", type: "number", required: false, default: 10, options: [] },
        { name: "region", type: "text", required: false, default: null, options: [] },
      ],
      results: [],
    });
  if (url.endsWith("/sales_desk/settings")) {
    saved.push(JSON.parse(init!.body as string));
    return json({ ...page, settings: [{ ...SETTING, value: 25 }] });
  }
  if (url.endsWith("/sales_desk/approval")) return json({ approval: null, actions: [] });
  if (url.endsWith("/admin/mcp/chat"))
    return new Promise((resolve, reject) => {
      init!.signal?.addEventListener("abort", () =>
        reject(new DOMException("aborted", "AbortError")),
      );
      turns.push({
        body: JSON.parse(init!.body as string),
        answer: (...events) =>
          resolve(
            new Response(events.map((e) => `data: ${JSON.stringify(e)}\n\n`).join(""), {
              status: 200,
            }),
          ),
      });
    });
  throw new Error(`nothing answers ${url}`);
}

const version = (amount: number, changed: string, summary = "Steady.") => ({
  type: "results",
  version: {
    shows: `Sales of May, ${amount}`,
    changed,
    at: "2026-12-25T10:00:00Z",
    results: {
      sales: {
        type: "rows",
        columns: ["region", "amount"],
        value: [{ region: "east", amount }],
        made_by: {
          call: "c1",
          tool: "run_sql",
          statement: "SELECT 1",
          command: null,
          total_rows: 1,
          truncated: false,
        },
      },
      summary: { type: "text", value: summary },
    },
    now: { amount },
  },
});
const text = (words: string) => ({ type: "text", text: words });
const DONE = { type: "done" };

beforeEach(() => {
  removeStored(viewKey("sales_desk"));
  removeStored(pageKey("sales_desk"));
  idb.clear();
  auth.capabilities = ["chat"];
  page = { settings: [SETTING], page: "own", views: ["results", "chat"], layout: LAYOUT };
  status = { configured: true, reason: "" };
  refusal = null;
  definitions = [];
  saved = [];
  turns = [];
  vi.spyOn(globalThis, "fetch").mockImplementation(async (url, init) =>
    answered(String(url), init),
  );
});
afterEach(() => vi.restoreAllMocks());

function open() {
  return render(
    <Routes>
      <Route path="/agents/:name" element={<AgentPage />} />
    </Routes>,
    { initialEntries: ["/agents/sales_desk"] },
  );
}

/** The one place to type: the question box, and the conversation's own once there is one. */
const prompt = () =>
  screen.queryByTestId("agent-question") ??
  within(screen.getByTestId("agent-conversation")).getByRole("textbox");

async function ask(question: string): Promise<Turn> {
  const before = turns.length;
  await screen.findByTestId("agent-results");
  fireEvent.change(prompt(), { target: { value: question } });
  fireEvent.keyDown(prompt(), { key: "Enter" });
  await waitFor(() => expect(turns).toHaveLength(before + 1));
  return turns[before];
}

const seen = (view: "Results" | "Chat") =>
  fireEvent.click(screen.getByRole("radio", { name: new RegExp(`^${view}`) }));
const result = (name: string) => screen.getByTestId(`agent-result-${name}`);

describe("an agent's page", () => {
  it("is drawn from its layout, with its opening message and its suggested questions", async () => {
    open();
    expect(await screen.findByTestId("agent-opening")).toHaveTextContent(
      "I know the sales figures.",
    );
    expect(screen.getByRole("button", { name: "How did May go?" })).toBeInTheDocument();
    expect(result("sales")).toHaveTextContent("Nothing yet");
    expect(screen.queryByTestId("agent-edit")).toBeNull();
  });

  it("shows its MCP address with a copy button", async () => {
    open();
    const address = await screen.findByTestId("agent-address");
    expect(address).toHaveTextContent("https://acme/mcp/agents/sales_desk");
    expect(
      within(address).getByRole("button", { name: "Copy the MCP address" }),
    ).toBeInTheDocument();
  });

  it("asks as the agent, with the further values, and shows what comes back", async () => {
    open();
    fireEvent.change(await screen.findByTestId("agent-value-region"), {
      target: { value: "east" },
    });
    const turn = await ask("How did May go?");
    expect(turn.body.agent).toBe("sales_desk");
    expect(turn.body.messages.at(-1)!.content).toBe("How did May go?\nregion: east");
    expect(turn.body.showing).toBeUndefined();
    turn.answer(version(30, "Everything is new"), text("May was good."), DONE);
    await waitFor(() => expect(result("sales")).toHaveTextContent("30"));
    expect(screen.getByTestId("agent-showing")).toHaveTextContent("Sales of May, 30");
    // The first results have nothing before them to differ from.
    expect(result("sales")).not.toHaveAttribute("data-changed");
    expect(screen.getByTestId("agent-conversation")).toHaveTextContent("May was good.");
  });

  it("marks only what an update changed, until it is seen, and says what is shown", async () => {
    open();
    (await ask("May")).answer(version(30, "New"), DONE);
    await waitFor(() => expect(result("sales")).toHaveTextContent("30"));
    const next = await ask("And with returns?");
    expect(next.body.showing).toEqual({ amount: 30 });
    next.answer(version(12, "Returns are taken off"), DONE);
    await waitFor(() => expect(result("sales")).toHaveTextContent("12"));
    expect(result("sales")).toHaveAttribute("data-changed");
    expect(result("summary")).not.toHaveAttribute("data-changed");
    fireEvent.pointerEnter(result("sales"));
    expect(result("sales")).not.toHaveAttribute("data-changed");
  });

  it("leaves the results as they are on a question beside them, and shows the reply there", async () => {
    open();
    (await ask("May")).answer(version(30, "New"), DONE);
    await waitFor(() => expect(result("sales")).toHaveTextContent("30"));
    (await ask("What is a region?")).answer(text("An area we sell in."), DONE);
    await waitFor(() =>
      expect(screen.getByTestId("agent-conversation")).toHaveTextContent("An area we sell in."),
    );
    expect(result("sales")).toHaveTextContent("30");
    expect(result("sales")).not.toHaveAttribute("data-changed");
  });

  it("keeps the last good results when a turn fails, and says so", async () => {
    open();
    (await ask("May")).answer(version(30, "New"), DONE);
    await waitFor(() => expect(result("sales")).toHaveTextContent("30"));
    (await ask("June")).answer({ type: "error", error: "The model did not answer." });
    expect(await screen.findByTestId("agent-failed")).toHaveTextContent(
      "The model did not answer. The results below are the last ones made.",
    );
    expect(result("sales")).toHaveTextContent("30");
  });

  it("makes an earlier update current from Chat, and the next message starts from it", async () => {
    open();
    (await ask("May")).answer(version(30, "New"), DONE);
    await waitFor(() => expect(result("sales")).toHaveTextContent("30"));
    (await ask("With returns")).answer(version(12, "Returns are taken off"), DONE);
    await waitFor(() => expect(result("sales")).toHaveTextContent("12"));
    seen("Chat");
    const updates = await screen.findAllByTestId("agent-update");
    expect(updates).toHaveLength(2);
    expect(updates[1]).toHaveTextContent("Results updated: Returns are taken off");
    // Each update shows its own results, inline.
    expect(within(updates[0]).getByTestId("agent-result-sales")).toHaveTextContent("30");
    expect(within(updates[1]).getByTestId("agent-result-sales")).toHaveTextContent("12");
    fireEvent.click(within(updates[0]).getByTestId("agent-open-results"));
    expect(result("sales")).toHaveTextContent("30");
    expect(screen.getByTestId("agent-showing")).toHaveTextContent("Earlier results");
    const next = await ask("Only the east");
    expect(next.body.showing).toEqual({ amount: 30 });
    next.answer(text("As shown."), DONE);
    await screen.findByText("As shown.");
    fireEvent.click(screen.getByTestId("agent-show-latest"));
    expect(result("sales")).toHaveTextContent("12");
  });

  it("clears the conversation and the results together", async () => {
    open();
    (await ask("May")).answer(version(30, "New"), text("Good."), DONE);
    await waitFor(() => expect(result("sales")).toHaveTextContent("30"));
    const clear = screen.getByTestId("agent-new-conversation");
    await waitFor(() => expect(clear).toBeEnabled());
    fireEvent.click(clear);
    expect(result("sales")).toHaveTextContent("Nothing yet");
    expect(screen.queryByTestId("agent-conversation")).toBeNull();
    const next = await ask("June");
    expect(next.body.showing).toBeUndefined();
    expect(next.body.messages).toHaveLength(1);
  });

  it("carries the agent and what is shown through a turn that goes by way of the browser", async () => {
    open();
    const turn = await ask("May");
    turn.answer(version(30, "New"), {
      type: "awaiting_client_tools",
      assistant_content: [{ type: "tool_use", id: "n1", name: "no_such_tool", input: {} }],
      server_tool_results: [],
      pending: [{ id: "n1", name: "no_such_tool", input: {} }],
    });
    await waitFor(() => expect(turns).toHaveLength(2));
    expect(turns[1].body).toMatchObject({ agent: "sales_desk", showing: { amount: 30 } });
  });

  it("opens on the results it was left showing, with what was being written", async () => {
    const first = open();
    (await ask("May")).answer(version(30, "New"), DONE);
    await waitFor(() => expect(result("sales")).toHaveTextContent("30"));
    (await ask("With returns")).answer(version(12, "Returns are taken off"), DONE);
    await waitFor(() => expect(result("sales")).toHaveTextContent("12"));
    seen("Chat");
    const updates = await screen.findAllByTestId("agent-update");
    fireEvent.click(within(updates[0]).getByTestId("agent-open-results"));
    fireEvent.change(prompt(), { target: { value: "Only the" } });
    fireEvent.change(screen.getByTestId("agent-value-region"), { target: { value: "east" } });
    first.unmount();
    open();
    await screen.findByTestId("agent-results");
    expect(prompt()).toHaveValue("Only the");
    expect(screen.getByTestId("agent-value-region")).toHaveValue("east");
    expect(result("sales")).toHaveTextContent("30");
    expect(screen.getByTestId("agent-showing")).toHaveTextContent("Earlier results");
    // What it says it shows is what the next message starts from.
    const next = await ask("Only the east");
    expect(next.body.showing).toEqual({ amount: 30 });
  });

  it("has one place to type once a conversation has started, and keeps the values asked with it", async () => {
    open();
    expect(await screen.findByTestId("agent-question")).toBeInTheDocument();
    expect(screen.queryByTestId("agent-conversation")).toBeNull();
    fireEvent.change(screen.getByTestId("agent-value-region"), { target: { value: "east" } });
    (await ask("May")).answer(version(30, "New"), DONE);
    await waitFor(() => expect(result("sales")).toHaveTextContent("30"));
    expect(screen.queryByTestId("agent-question")).toBeNull();
    expect(screen.queryByTestId("agent-ask")).toBeNull();
    // The values still go with what is typed under the conversation.
    fireEvent.change(screen.getByTestId("agent-value-region"), { target: { value: "west" } });
    const next = await ask("June");
    expect(next.body.messages.at(-1)!.content).toBe("June\nregion: west");
  });

  it("draws a result that opens on a query, and the result once a message gives it", async () => {
    const opening = { kind: "query", name: "", sql: "SELECT 1", values: [], by: [] };
    page = {
      ...page,
      layout: [
        block("question_box", { placeholder: "" }),
        block("table", { result: "sales", source: opening, filters: {} }),
      ],
    };
    open();
    const opened = await screen.findByTestId("agent-widget-1");
    await waitFor(() => expect(opened).toHaveTextContent("7"));
    expect(within(opened).getByRole("heading")).toHaveTextContent("Sales");
    (await ask("May")).answer(version(30, "New"), DONE);
    await waitFor(() => expect(result("sales")).toHaveTextContent("30"));
    expect(screen.queryByTestId("agent-widget-1")).toBeNull();
    fireEvent.click(screen.getByTestId("agent-reset"));
    await waitFor(() => expect(screen.getByTestId("agent-widget-1")).toHaveTextContent("7"));
  });

  it("opens in the view last used", async () => {
    const first = open();
    await screen.findByTestId("agent-results");
    seen("Chat");
    first.unmount();
    open();
    expect(await screen.findByTestId("agent-chat")).toBeInTheDocument();
  });

  it("offers one view only where the agent has one, with its settings above the chat", async () => {
    page = { ...page, views: ["chat"] };
    open();
    expect(await screen.findByTestId("agent-chat")).toBeInTheDocument();
    expect(screen.queryByTestId("agent-view")).toBeNull();
    expect(screen.getByTestId("agent-value-limit")).toBeInTheDocument();
  });

  it("keeps a person's own setting", async () => {
    open();
    const limit = await screen.findByTestId("agent-value-limit");
    fireEvent.change(limit, { target: { value: "25" } });
    fireEvent.blur(limit);
    await waitFor(() => expect(saved).toEqual([{ values: { limit: 25 } }]));
  });

  it("says when no AI model is configured, and gives the MCP address", async () => {
    status = { configured: false, reason: "no model is set" };
    open();
    const said = await screen.findByTestId("agent-no-model");
    expect(said).toHaveTextContent("no model is set");
    expect(said).toHaveTextContent("https://acme/mcp/agents/sales_desk");
    expect(screen.getByTestId("agent-ask")).toBeDisabled();
  });

  it("says so without the reason to a person who is not told it", async () => {
    status = { configured: false, reason: null };
    open();
    expect(await screen.findByTestId("agent-no-model")).toHaveTextContent(
      "The chat cannot run: no AI model is set up.",
    );
  });

  it.each([
    ["not_found", "No agent named sales_desk"],
    ["no_chat_page", "The agent sales_desk has no chat page"],
  ])("refuses an address by name: %s", async (code, words) => {
    refusal = { code, name: "sales_desk" };
    open();
    expect(await screen.findByTestId("agent-refused")).toHaveTextContent(words);
  });

  it("offers its form to whoever may define it, and to no one else", async () => {
    auth.capabilities = ["chat", "agent_rw"];
    definitions = [{ name: "sales_desk" }];
    open();
    expect(await screen.findByTestId("agent-edit")).toHaveAttribute(
      "href",
      "/commands?command=agent%3Asales_desk",
    );
  });
});
