// Copyright (c) 2026 Kenneth Stott
// Canary: 9d1e7b52-6a04-4c3f-8e21-b5f0a7c3d914
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2465 (AN AGENT IS ALIGNED ON ONE KIND OF RESPONSE; A FILTER IS A PAGE VALUE): a
// profitability agent whose page holds data widgets opens with them drawn, without a call to a
// model. A message changes what they show, and Reset returns to the opening view.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { Route, Routes } from "react-router-dom";
import type { AgentBlock } from "../../../api/agents";
import { removeStored } from "../../../lib/browserStorage";
import { fireEvent, render, screen, waitFor, within } from "../../../test-utils/render";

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
    role: { id: "analyst" },
    actingRoles: "analyst",
    availableRoles: [{ id: "analyst" }],
    selectedRole: { id: "analyst" },
    selectedRoles: [{ id: "analyst" }],
    derivedRoles: [],
    selectedDerivedRoles: [],
    roles: [],
    displayName: "Ada",
  }),
}));

import { AgentPage } from "../../AgentPage";
import { pageKey, viewKey } from "../agentPage";

const OFFER = {
  name: "profitability",
  domainId: "finance",
  purpose: "Profitability by region",
  domains: ["finance"],
  commands: [],
  openingMessage: "Profit by region, as of today.",
  suggestedQuestions: ["Why did the west fall?"],
  chatPage: true,
  uri: "provisa://acme/finance/agents/profitability",
  mcpAddress: "https://acme/mcp/agents/profitability",
  shipped: false,
};
const block = (widget: string, parameters: Record<string, unknown>): AgentBlock => ({
  widget,
  width: "whole",
  parameters,
});
const source = (kind: string, more: Record<string, unknown>) => ({
  kind,
  name: "",
  sql: "",
  values: [],
  by: [],
  ...more,
});
const LAYOUT = [
  block("filter", {
    name: "region",
    label: "Region",
    type: "choice",
    options: ["east", "west"],
    default: "east",
  }),
  block("number", {
    source: source("metric", { name: "finance.profit" }),
    filters: { region: "region", product: "product" },
    column: "value",
    label: "Profit",
  }),
  block("table", {
    source: source("query", {
      sql: "SELECT product, margin FROM finance.margins WHERE region = $1",
      values: ["region"],
    }),
    filters: {},
    label: "Margins",
  }),
  block("button", { label: "Explain the margins", does: "ask", target: "Explain the margins" }),
  block("conversation", { place: "page" }),
  block("filter", { name: "product", label: "Product", type: "text", options: [], default: null }),
  block("question_box", { placeholder: "" }),
];
const ADDED = block("table", {
  result: "profit",
  source: source("query", { sql: "SELECT region, profit FROM finance.profit" }),
  filters: {},
  label: "",
});

interface Read {
  at: number;
  values: Record<string, unknown>;
}
let reads: Read[];
let refuse: number | null;
let layout: AgentBlock[];
let pinned: unknown[];
let mayEdit: boolean;
let chats: string[];
interface Turn {
  body: Record<string, unknown>;
  answer: (...events: Record<string, unknown>[]) => void;
}
let turns: Turn[];

const json = (body: unknown, code = 200) => new Response(JSON.stringify(body), { status: code });
const PROFIT: Record<string, number> = { east: 1200, west: 300 };

function rows(at: number, values: Record<string, unknown>) {
  const region = String(values.region);
  const answer =
    at === 1
      ? { columns: ["value"], rows: [{ value: PROFIT[region] }] }
      : at === 2
        ? { columns: ["product", "margin"], rows: [{ product: `${region}-widget`, margin: 0.4 }] }
        : { columns: ["region", "profit"], rows: [{ region: "all", profit: 1500 }] };
  return {
    ...answer,
    total_rows: 1,
    truncated: false,
    at: "2026-12-26T09:00:00Z",
    statement: null,
  };
}

function answered(url: string, init: RequestInit | undefined): Response | Promise<Response> {
  if (url.includes("/admin/mcp/chat/status?agent=")) return json({ configured: true, reason: "" });
  if (url.endsWith("/admin/agent-definitions/profitability/pin")) {
    pinned.push(JSON.parse(init!.body as string));
    layout = [...layout, ADDED];
    return json({ name: "profitability" });
  }
  if (url.endsWith("/admin/agent-definitions"))
    return json({ agents: mayEdit ? [{ name: "profitability" }] : [] });
  if (url.endsWith("/admin/agents/profitability")) return json(OFFER);
  if (url.endsWith("/profitability/page"))
    return json({ settings: [], page: "own", views: ["results", "chat"], layout });
  if (url.endsWith("/profitability/contract"))
    return json({
      ask: [{ name: "question", type: "text", required: true, default: null, options: [] }],
      results: [],
    });
  const widget = url.match(/\/profitability\/widgets\/(\d+)\/rows$/);
  if (widget) {
    const at = Number(widget[1]);
    const values = (JSON.parse(init!.body as string) as { values: Record<string, unknown> }).values;
    reads.push({ at, values });
    if (at === refuse)
      return json(
        {
          detail: "",
          code: "agents.widget_refused",
          params: { reason: "analyst may not read finance.margins" },
        },
        403,
      );
    return json(rows(at, values));
  }
  if (url.endsWith("/admin/mcp/chat")) {
    chats.push(url);
    return new Promise((resolve) => {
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
  }
  throw new Error(`nothing answers ${url}`);
}

beforeEach(() => {
  removeStored(viewKey("profitability"));
  removeStored(pageKey("profitability"));
  idb.clear();
  reads = [];
  refuse = null;
  layout = LAYOUT;
  pinned = [];
  mayEdit = false;
  auth.capabilities = ["chat"];
  chats = [];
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
    { initialEntries: ["/agents/profitability"] },
  );
}

const widget = (at: number) => screen.getByTestId(`agent-widget-${at}`);
const drawnFor = async (region: string) => {
  await waitFor(() => expect(widget(1)).toHaveTextContent(PROFIT[region].toLocaleString("en")));
  await waitFor(() => expect(widget(2)).toHaveTextContent(`${region}-widget`));
};

describe("a profitability agent with data widgets", () => {
  it("opens with its widgets drawn and no call to a model", async () => {
    open();
    await screen.findByTestId("agent-widget-1");
    await drawnFor("east");
    expect(screen.getByTestId("agent-value-region")).toHaveValue("east");
    expect(screen.getByTestId("agent-widget-1-at")).toBeInTheDocument();
    expect(reads.filter((r) => r.at === 1)[0].values).toEqual({ region: "east", product: null });
    expect(chats).toEqual([]);
    // At the opening there is nothing to reset to.
    expect(screen.getByTestId("agent-reset")).toBeDisabled();
  });

  it("switches a chart of its own to a table in the row of its heading", async () => {
    const own = block("chart", {
      source: source("query", { sql: "SELECT region, profit FROM finance.profit" }),
      filters: {},
      label: "Profit by region",
      table_switch: true,
    });
    layout = [...LAYOUT, own];
    open();
    const drawn = within(await screen.findByTestId(`agent-widget-${LAYOUT.length}`));
    await drawn.findByTestId("agent-answer-view");
    const head = within(drawn.getByRole("heading", { name: "Profit by region" }).parentElement!);
    fireEvent.click(head.getByLabelText("Table"));
    expect(drawn.getByRole("cell", { name: "all" })).toBeInTheDocument();
    fireEvent.click(head.getByLabelText("Chart"));
    expect(drawn.queryByRole("cell", { name: "all" })).not.toBeInTheDocument();
  });

  it("reads again with a page value the person sets", async () => {
    open();
    await drawnFor("east");
    fireEvent.click(screen.getByTestId("agent-value-region"));
    fireEvent.click(await screen.findByRole("option", { name: "west", hidden: true }));
    await drawnFor("west");
    expect(reads.at(-1)!.values).toEqual({ region: "west", product: null });
    expect(chats).toEqual([]);
  });

  it("opens again with the page values it was left with, until it is reset", async () => {
    const first = open();
    await drawnFor("east");
    fireEvent.click(screen.getByTestId("agent-value-region"));
    fireEvent.click(await screen.findByRole("option", { name: "west", hidden: true }));
    await drawnFor("west");
    first.unmount();
    const second = open();
    expect(await screen.findByTestId("agent-value-region")).toHaveValue("west");
    await drawnFor("west");
    fireEvent.click(screen.getByTestId("agent-reset"));
    await drawnFor("east");
    second.unmount();
    open();
    expect(await screen.findByTestId("agent-value-region")).toHaveValue("east");
    await drawnFor("east");
  });

  it("reads once for a typed value, when it is left, not for each key", async () => {
    open();
    await drawnFor("east");
    const before = reads.length;
    const box = screen.getByTestId("agent-value-product");
    fireEvent.change(box, { target: { value: "w" } });
    fireEvent.change(box, { target: { value: "widgets" } });
    expect(reads).toHaveLength(before);
    fireEvent.blur(box);
    await waitFor(() =>
      expect(reads.at(-1)!.values).toEqual({ region: "east", product: "widgets" }),
    );
    // One read for each data widget, and no more.
    expect(reads.length - before).toBe(2);
  });

  it("does not offer to clear a value a query of the page binds", async () => {
    open();
    await drawnFor("east");
    const region = screen.getByTestId("agent-value-region");
    expect(region).toBeRequired();
    expect(region.parentElement!.querySelector("button")).toBeNull();
  });

  it("puts a query an answer read on the page, for whoever may change the agent", async () => {
    mayEdit = true;
    auth.capabilities = ["chat", "agent_rw"];
    open();
    await drawnFor("east");
    fireEvent.change(await screen.findByTestId("agent-question"), {
      target: { value: "Profit everywhere?" },
    });
    fireEvent.click(screen.getByTestId("agent-ask"));
    await waitFor(() => expect(turns).toHaveLength(1));
    turns[0].answer(
      {
        type: "tool_use",
        id: "t1",
        name: "run_sql",
        input: { sql: "SELECT region, profit FROM finance.profit" },
      },
      { type: "tool_result", id: "t1", name: "run_sql", is_error: false },
      { type: "text", text: "1,500 in all." },
      { type: "done" },
    );
    fireEvent.click(await screen.findByTestId("agent-add-query-1-table"));
    await waitFor(() =>
      expect(pinned).toEqual([
        {
          widget: "table",
          sql: "SELECT region, profit FROM finance.profit",
          question: "Profit everywhere?",
          result: null,
        },
      ]),
    );
    const added = await screen.findByTestId(`agent-widget-${LAYOUT.length}`);
    await waitFor(() => expect(added).toHaveTextContent("1500"));
  });

  it("offers nothing to put on the page to whoever may not change the agent", async () => {
    open();
    await drawnFor("east");
    fireEvent.change(await screen.findByTestId("agent-question"), {
      target: { value: "Profit everywhere?" },
    });
    fireEvent.click(screen.getByTestId("agent-ask"));
    await waitFor(() => expect(turns).toHaveLength(1));
    turns[0].answer(
      { type: "tool_use", id: "t1", name: "run_sql", input: { sql: "SELECT 1" } },
      { type: "tool_result", id: "t1", name: "run_sql", is_error: false },
      { type: "text", text: "One." },
      { type: "done" },
    );
    await screen.findByText("One.");
    expect(screen.queryByTestId("agent-add-to-page")).toBeNull();
  });

  it("is changed by a message, gives the page values with it, and Reset returns the opening", async () => {
    open();
    await drawnFor("east");
    fireEvent.click(screen.getByTestId("agent-button"));
    await waitFor(() => expect(turns).toHaveLength(1));
    expect(turns[0].body.values).toEqual({ region: "east", product: null });
    turns[0].answer(
      {
        type: "results",
        version: {
          shows: "Profit in the west",
          changed: "The region is west",
          at: "2026-12-26T09:05:00Z",
          results: {},
          now: { values: { region: "west" } },
          values: { region: "west" },
        },
      },
      { type: "text", text: "The west sells fewer widgets." },
      { type: "done" },
    );
    await drawnFor("west");
    expect(screen.getByTestId("agent-value-region")).toHaveValue("west");
    const reset = screen.getByTestId("agent-reset");
    await waitFor(() => expect(reset).toBeEnabled());
    fireEvent.click(reset);
    await drawnFor("east");
    expect(screen.getByTestId("agent-value-region")).toHaveValue("east");
    // Reset keeps the conversation.
    expect(screen.getByTestId("agent-conversation")).toHaveTextContent(
      "The west sells fewer widgets.",
    );
    expect(turns).toHaveLength(1);
  });

  it("says in its place that a widget was refused, and draws the others", async () => {
    refuse = 2;
    open();
    expect(await screen.findByTestId("agent-widget-2-refused")).toHaveTextContent(
      "analyst may not read finance.margins",
    );
    await waitFor(() => expect(widget(1)).toHaveTextContent("1,200"));
  });
});
