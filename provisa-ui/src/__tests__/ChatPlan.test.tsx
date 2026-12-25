// Copyright (c) 2026 Kenneth Stott
// Canary: a1eed24b-5c18-4029-ac53-f26b57839239
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2455: for a request that needs several steps Polly's panel shows her plan: each step in plain
// words, ticked off as it finishes, its result (or why it failed) under it. The strip of tool names
// is not the plan and stays as it was.

import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { render, screen, waitFor, fireEvent, within } from "../test-utils/render";
import { ChatPanel } from "../components/ChatPanel";
import { removeStored } from "../lib/browserStorage";
import { promptHistoryKey } from "../hooks/usePromptHistory";

vi.mock("../context/AuthContext", () => ({
  useAuth: () => ({
    role: { id: "analyst" },
    selectedRoles: [{ id: "analyst" }],
    givenName: "Ada",
    familyName: "Lovelace",
    displayName: null,
    email: null,
    picture: null,
  }),
}));
vi.mock("../api/mcpChat", () => ({
  fetchMcpChatStatus: async () => ({ configured: true, reason: "" }),
}));
vi.mock("../mcp/readBack", () => ({
  readBack: async () => ({ shown: true, screen: null }),
}));

const CSS = readFileSync(resolve(__dirname, "../components/ChatPlan.css"), "utf8");

type Ev = Record<string, unknown>;
type Round = { send: (...events: Ev[]) => void; end: () => void };

/** Each POST opens a stream the test writes events to and ends. */
let rounds: Round[];
let bodies: { messages: { role: string; content: unknown }[] }[];
let fetchMock: ReturnType<typeof vi.spyOn>;

beforeEach(() => {
  rounds = [];
  bodies = [];
  removeStored(promptHistoryKey());
  fetchMock = vi.spyOn(globalThis, "fetch").mockImplementation(async (_url, init) => {
    bodies.push(JSON.parse(String(init?.body)));
    const encoder = new TextEncoder();
    const stream = new ReadableStream<Uint8Array>({
      start(controller) {
        init?.signal?.addEventListener("abort", () =>
          controller.error(new DOMException("aborted", "AbortError")),
        );
        rounds.push({
          send: (...events) =>
            events.forEach((e) =>
              controller.enqueue(encoder.encode(`data: ${JSON.stringify(e)}\n\n`)),
            ),
          end: () => controller.close(),
        });
      },
    });
    return new Response(stream, { status: 200 });
  });
});

afterEach(() => {
  fetchMock.mockRestore();
});

const REGISTER = "Register the orders table";
const RELATE = "Relate it to customers";
const CHART = "Chart the result";
const step = (text: string, status: string, result?: string) => ({ text, status, result });
const plan = (...steps: Ev[]): Ev => ({ type: "plan", steps });

async function type(text: string) {
  const box = await screen.findByPlaceholderText(/Ask me a question/);
  fireEvent.change(box, { target: { value: text } });
  fireEvent.keyDown(box, { key: "Enter" });
}

async function ask(text: string): Promise<Round> {
  const before = rounds.length;
  if (screen.queryByTestId("chat-panel") === null) {
    fireEvent.click(screen.getByTestId("chat-panel-toggle"));
  }
  await type(text);
  return round(before + 1);
}

async function round(n: number): Promise<Round> {
  await waitFor(() => expect(rounds).toHaveLength(n));
  return rounds[n - 1];
}

const idle = () => waitFor(() => expect(screen.queryByTestId("chat-panel-stop")).toBeNull());
const steps = () => screen.getAllByTestId("chat-plan-step");
const statuses = () => steps().map((s) => s.getAttribute("data-status"));

describe("Polly's plan", () => {
  it("lists the steps in her words, then ticks one and shows its result under it", async () => {
    render(<ChatPanel />);
    const r = await ask("register orders, relate it and chart it");
    r.send(plan(step(REGISTER, "running"), step(RELATE, "pending"), step(CHART, "pending")));
    await waitFor(() => expect(steps()).toHaveLength(3));
    expect(statuses()).toEqual(["running", "pending", "pending"]);
    expect(steps()[0]).toHaveTextContent(REGISTER);
    expect(within(steps()[0]).getByText("In progress")).toBeInTheDocument();

    r.send(
      plan(
        step(REGISTER, "done", "sales.orders is registered."),
        step(RELATE, "running"),
        step(CHART, "pending"),
      ),
    );
    await waitFor(() => expect(statuses()).toEqual(["done", "running", "pending"]));
    expect(within(steps()[0]).getByTestId("chat-plan-result")).toHaveTextContent(
      "sales.orders is registered.",
    );
    expect(within(steps()[0]).getByText("Done")).toBeInTheDocument();
    expect(within(steps()[1]).queryByTestId("chat-plan-result")).toBeNull();
  });

  it("shows a failed step with its reason", async () => {
    render(<ChatPanel />);
    const r = await ask("register orders and chart it");
    r.send(plan(step(REGISTER, "failed", "You may not register tables."), step(CHART, "pending")));
    await waitFor(() => expect(statuses()).toEqual(["failed", "pending"]));
    expect(within(steps()[0]).getByText("Failed")).toBeInTheDocument();
    expect(steps()[0]).toHaveTextContent("You may not register tables.");
  });

  it("follows a step added and a step dropped", async () => {
    render(<ChatPanel />);
    const r = await ask("register orders and chart it");
    r.send(plan(step(REGISTER, "running"), step(CHART, "pending")));
    await waitFor(() => expect(steps()).toHaveLength(2));
    r.send(plan(step(REGISTER, "running"), step(RELATE, "pending"), step(CHART, "pending")));
    await waitFor(() => expect(steps()).toHaveLength(3));
    expect(steps()[1]).toHaveTextContent(RELATE);
    r.send(plan(step(REGISTER, "running"), step(CHART, "pending")));
    await waitFor(() => expect(steps()).toHaveLength(2));
    expect(screen.queryByText(RELATE)).toBeNull();
  });

  it("stays one list when the turn goes through the browser, and the strip names only tools", async () => {
    render(<ChatPanel />);
    const first = await ask("register orders and chart it");
    first.send(
      plan(step(REGISTER, "running"), step(CHART, "pending")),
      { type: "tool_use", id: "e1", name: "search_catalog", input: {} },
      { type: "tool_result", id: "e1", name: "search_catalog", is_error: false },
      {
        type: "awaiting_client_tools",
        pending: [],
        assistant_content: [{ type: "tool_use", id: "t1", name: "search_catalog", input: {} }],
        server_tool_results: [{ type: "tool_result", tool_use_id: "t1", content: "[]" }],
      },
    );
    first.end();
    const second = await round(2);
    second.send(
      plan(step(REGISTER, "done", "Registered."), step(CHART, "done", "A chart.")),
      { type: "text", text: "All of it is done." },
      { type: "done" },
    );
    second.end();
    await idle();
    expect(screen.getAllByTestId("chat-plan")).toHaveLength(1);
    expect(statuses()).toEqual(["done", "done"]);
    expect(screen.getByText("All of it is done.")).toBeInTheDocument();
    const strip = screen.getAllByTestId("chat-panel-tool-badge");
    expect(strip.map((b) => b.textContent)).toEqual(["search_catalog"]);
  });

  it("shows no plan for a simple question, and keeps the last answer's plan with it", async () => {
    render(<ChatPanel />);
    const r = await ask("register orders and chart it");
    r.send(plan(step(REGISTER, "done", "Registered."), step(CHART, "done", "A chart.")), {
      type: "text",
      text: "Done both.",
    });
    r.end();
    await idle();
    const q = await ask("how many orders are there?");
    q.send({ type: "text", text: "There are 12." });
    q.end();
    await idle();
    expect(screen.getAllByTestId("chat-plan")).toHaveLength(1);
    const rows = screen.getAllByTestId("chat-message");
    expect(within(rows[1]).getByTestId("chat-plan")).toBeInTheDocument();
    expect(rows[1]).toHaveTextContent("Done both.");
    expect(within(rows[3]).queryByTestId("chat-plan")).toBeNull();
  });

  it("is still there when the panel is closed and opened again, without playing again", async () => {
    render(<ChatPanel />);
    const r = await ask("register orders and chart it");
    r.send(plan(step(REGISTER, "done", "Registered."), step(CHART, "running")));
    await waitFor(() => expect(statuses()).toEqual(["done", "running"]));
    expect(screen.getByTestId("chat-plan")).toHaveAttribute("data-animate", "true");
    // The last tick comes with the turn's end, and still plays.
    r.send(plan(step(REGISTER, "done", "Registered."), step(CHART, "done", "A chart.")), {
      type: "text",
      text: "Done.",
    });
    r.end();
    await idle();
    expect(statuses()).toEqual(["done", "done"]);
    expect(screen.getByTestId("chat-plan")).toHaveAttribute("data-animate", "true");
    fireEvent.click(screen.getByTestId("chat-panel-close"));
    expect(screen.queryByTestId("chat-plan")).toBeNull();
    fireEvent.click(screen.getByTestId("chat-panel-toggle"));
    const shown = await screen.findByTestId("chat-plan");
    expect(shown).toHaveAttribute("data-animate", "false");
    expect(steps()[0]).toHaveTextContent("Registered.");
  });

  it("says a step was not finished when the turn is stopped on it", async () => {
    render(<ChatPanel />);
    const r = await ask("register orders and chart it");
    r.send(plan(step(REGISTER, "running"), step(CHART, "pending")));
    await waitFor(() => expect(statuses()).toEqual(["running", "pending"]));
    fireEvent.click(screen.getByTestId("chat-panel-stop"));
    await idle();
    expect(statuses()).toEqual(["unfinished", "pending"]);
    expect(within(steps()[0]).getByText("Not finished")).toBeInTheDocument();
    expect(within(steps()[1]).getByText("Not started")).toBeInTheDocument();
  });

  it("is announced: the live region is there before the plan, and a step is read whole", async () => {
    render(<ChatPanel />);
    const r = await ask("register orders and chart it");
    const region = screen.getByTestId("chat-plan-region");
    expect(region).toHaveAttribute("aria-live", "polite");
    r.send(plan(step(REGISTER, "running"), step(CHART, "pending")));
    await waitFor(() => expect(steps()).toHaveLength(2));
    expect(region).toContainElement(screen.getByRole("list", { name: "Polly's plan" }));
    for (const s of steps()) expect(s).toHaveAttribute("aria-atomic", "true");
  });
});

describe("the plan's animation", () => {
  it("animates the tick and the running step", () => {
    expect(CSS).toMatch(/\[data-animate="true"\] \[data-status="done"\] \.chat-plan-mark/);
    expect(CSS).toMatch(/\[data-status="running"\] \.chat-plan-mark/);
  });

  it("is off under reduced motion", () => {
    const m = /@media\s*\(prefers-reduced-motion:\s*reduce\)\s*\{([\s\S]*?\})\s*\}/.exec(CSS);
    expect(m, "a reduced-motion block").not.toBeNull();
    expect(m![1]).toMatch(/animation:\s*none/);
  });
});
