// Copyright (c) 2026 Kenneth Stott
// Canary: 9f2a6c41-7e03-4d58-b1c9-5a8e3d07f2b6
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2434 (amended 2026-12-21, ON THE INPUT, LIKE APPLE MESSAGES): after each answer of Polly's
// the obvious next step is one click away. Up to three chips, chosen from what the answer
// produced, sit in a compact row on the top edge of her input. Choosing one fills the input with
// its text, the caret at its end; nothing is sent until Enter. Typing or pasting into the empty
// input, or the row's x, hides it until the next answer. Left and Right reach the chips from the
// empty input. The numbered starters of REQ-1806 are unchanged.

import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { render, screen, waitFor, fireEvent, within } from "../test-utils/render";
import { ChatPanel } from "../components/ChatPanel";
import { usePolly } from "../context/pollyState";
import { removeStored } from "../lib/browserStorage";
import { promptHistoryKey } from "../hooks/usePromptHistory";
import type { Capability } from "../types/auth";

const auth = vi.hoisted(() => ({ capabilities: [] as Capability[] }));
vi.mock("../context/AuthContext", () => ({
  useAuth: () => ({
    role: { id: "analyst" },
    selectedRoles: [{ id: "analyst" }],
    capabilities: auth.capabilities,
    givenName: "Ada",
    familyName: "Lovelace",
    displayName: null,
    email: null,
    picture: null,
  }),
}));

const fetchMcpChatStatus = vi.fn();
vi.mock("../api/mcpChat", () => ({
  fetchMcpChatStatus: () => fetchMcpChatStatus(),
}));
vi.mock("../mcp/readBack", () => ({
  readBack: async () => ({ shown: true, screen: null }),
}));

type Ev = Record<string, unknown>;

function sse(events: Ev[]): Response {
  return new Response(events.map((e) => `data: ${JSON.stringify(e)}\n\n`).join(""), {
    status: 200,
  });
}

/** Each POST waits until the test answers it with its events. */
let pending: ((events: Ev[]) => void)[];
let fetchMock: ReturnType<typeof vi.spyOn>;

beforeEach(() => {
  pending = [];
  auth.capabilities = ["create_view"];
  removeStored(promptHistoryKey());
  fetchMcpChatStatus.mockReset();
  fetchMcpChatStatus.mockResolvedValue({ configured: true, reason: "" });
  fetchMock = vi.spyOn(globalThis, "fetch").mockImplementation(
    () =>
      new Promise<Response>((resolve) => {
        pending.push((events) => resolve(sse(events)));
      }),
  );
});

afterEach(() => {
  fetchMock.mockRestore();
});

/** The scenario's answer: a result of 100 sampled rows (its own LIMIT 100, filled). */
const SAMPLED_RESULT: Ev[] = [
  { type: "tool_use", id: "q1", name: "run_sql", input: { sql: "SELECT * FROM orders LIMIT 100" } },
  {
    type: "tool_result",
    id: "q1",
    name: "run_sql",
    is_error: false,
    row_count: 100,
    total_rows: 100,
    truncated: false,
    sampled: true,
  },
  { type: "text", text: "Here are 100 of the orders." },
  { type: "done" },
];

/** An answer whose query gave the first 100 of 2,500 rows: partial, no sample. */
const PARTIAL_RESULT: Ev[] = [
  { type: "tool_use", id: "q1", name: "run_sql", input: { sql: "SELECT * FROM orders" } },
  {
    type: "tool_result",
    id: "q1",
    name: "run_sql",
    is_error: false,
    row_count: 100,
    total_rows: 2500,
    truncated: true,
    sampled: false,
  },
  { type: "text", text: "Here are 100 of the 2,500 orders." },
  { type: "done" },
];

/** A tour step's question and stored answer, shown in Polly's conversation (REQ-2012). */
function TourStep() {
  const { showExchange } = usePolly();
  return (
    <button onClick={() => showExchange({ question: "What is this page?", answer: "Orders." })}>
      tour step
    </button>
  );
}

async function openBox(): Promise<HTMLTextAreaElement> {
  fireEvent.click(screen.getByTestId("chat-panel-toggle"));
  return (await screen.findByPlaceholderText(/Ask me a question/)) as HTMLTextAreaElement;
}

/** Send `text` and answer it with `events`, waiting until the answer has ended. */
async function exchange(box: HTMLTextAreaElement, text: string, events: Ev[]) {
  const asked = pending.length;
  fireEvent.change(box, { target: { value: text } });
  fireEvent.keyDown(box, { key: "Enter" });
  await waitFor(() => expect(pending).toHaveLength(asked + 1));
  pending[asked](events);
  await waitFor(() => expect(screen.queryByTestId("chat-panel-stop")).toBeNull());
}

const chips = () => screen.queryAllByTestId("chat-panel-follow-up").map((c) => c.textContent);

describe("Polly's follow-up chips (REQ-2434)", () => {
  it("runs the requirement's scenario", async () => {
    render(<ChatPanel />);
    const box = await openBox();
    await exchange(box, "show me the orders", SAMPLED_RESULT);

    // A row of chips on the top edge of the input offers Chart this and Apply to all the data.
    const row = await screen.findByTestId("chat-panel-follow-ups");
    expect(row.nextElementSibling?.contains(box)).toBe(true);
    expect(chips()).toEqual(["Chart this", "Apply to all the data", "Save as view"]);
    expect(within(row).getByRole("button", { name: "Hide suggestions" })).toBeInTheDocument();

    // Choosing Apply to all the data fills the input, the caret at its end, and sends nothing.
    const sent = fetchMock.mock.calls.length;
    fireEvent.click(screen.getByRole("button", { name: "Apply to all the data" }));
    await waitFor(() => expect(box.value).toBe("Apply to all the data"));
    expect(document.activeElement).toBe(box);
    expect(box.selectionStart).toBe("Apply to all the data".length);
    expect(fetchMock.mock.calls.length).toBe(sent);

    // Enter sends it.
    fireEvent.keyDown(box, { key: "Enter" });
    await waitFor(() => expect(pending).toHaveLength(2));
    expect(JSON.stringify(fetchMock.mock.calls[sent][1])).toContain("Apply to all the data");
    pending[1](SAMPLED_RESULT);
    await waitFor(() => expect(screen.queryByTestId("chat-panel-stop")).toBeNull());

    // After the next answer, typing a letter into the empty input hides that answer's chips, and
    // emptying the input again does not bring them back.
    await screen.findByTestId("chat-panel-follow-ups");
    fireEvent.change(box, { target: { value: "a" } });
    expect(screen.queryByTestId("chat-panel-follow-ups")).toBeNull();
    fireEvent.change(box, { target: { value: "" } });
    expect(screen.queryByTestId("chat-panel-follow-ups")).toBeNull();
  });

  it("offers Apply to all the data for a partial result too", async () => {
    render(<ChatPanel />);
    const box = await openBox();
    await exchange(box, "show me the orders", PARTIAL_RESULT);
    await waitFor(() =>
      expect(chips()).toEqual(["Chart this", "Apply to all the data", "Save as view"]),
    );
  });

  it("keeps the row hidden through closing and opening the panel", async () => {
    render(<ChatPanel />);
    const box = await openBox();
    await exchange(box, "show me the orders", SAMPLED_RESULT);
    fireEvent.click(await screen.findByTestId("chat-panel-follow-ups-dismiss"));
    fireEvent.click(screen.getByTestId("chat-panel-close"));
    await openBox();
    expect(screen.queryByTestId("chat-panel-follow-ups")).toBeNull();
  });

  it("offers no chips of an earlier answer for a tour step's stored answer", async () => {
    render(
      <>
        <TourStep />
        <ChatPanel />
      </>,
    );
    const box = await openBox();
    await exchange(box, "show me the orders", SAMPLED_RESULT);
    await screen.findByTestId("chat-panel-follow-ups");
    fireEvent.click(screen.getByRole("button", { name: "tour step" }));
    await screen.findByText("Orders.");
    expect(screen.queryByTestId("chat-panel-follow-ups")).toBeNull();
  });

  it("the x hides the row until the next answer", async () => {
    render(<ChatPanel />);
    const box = await openBox();
    await exchange(box, "show me the orders", SAMPLED_RESULT);
    fireEvent.click(await screen.findByTestId("chat-panel-follow-ups-dismiss"));
    expect(screen.queryByTestId("chat-panel-follow-ups")).toBeNull();

    await exchange(box, "and again", SAMPLED_RESULT);
    expect(await screen.findByTestId("chat-panel-follow-ups")).toBeInTheDocument();
  });

  it("is replaced by the next answer's chips", async () => {
    render(<ChatPanel />);
    const box = await openBox();
    await exchange(box, "show me the orders", SAMPLED_RESULT);
    await waitFor(() => expect(chips()).toContain("Chart this"));
    await exchange(box, "write me the query", [
      { type: "text", text: "```sql\nSELECT * FROM orders\n```" },
      { type: "done" },
    ]);
    await waitFor(() => expect(chips()).toEqual(["Run it", "Explain it"]));
  });

  it("offers Fix it after a failed query", async () => {
    render(<ChatPanel />);
    const box = await openBox();
    await exchange(box, "show me the orders", [
      { type: "tool_use", id: "q1", name: "run_sql", input: { sql: "SELECT * FROM nope" } },
      { type: "tool_result", id: "q1", name: "run_sql", is_error: true },
      { type: "text", text: "That table does not exist." },
      { type: "done" },
    ]);
    await waitFor(() => expect(chips()).toEqual(["Fix it"]));
  });

  it("never offers Save as view to a role that may not create one", async () => {
    auth.capabilities = [];
    render(<ChatPanel />);
    const box = await openBox();
    await exchange(box, "show me the orders", SAMPLED_RESULT);
    await waitFor(() => expect(chips()).toEqual(["Chart this", "Apply to all the data"]));
  });

  it("moves between the chips with Left and Right from the empty input", async () => {
    render(<ChatPanel />);
    const box = await openBox();
    await exchange(box, "show me the orders", SAMPLED_RESULT);
    await screen.findByTestId("chat-panel-follow-ups");
    const [chart, all, save] = screen.getAllByTestId("chat-panel-follow-up");

    box.focus();
    fireEvent.keyDown(box, { key: "ArrowRight" });
    expect(document.activeElement).toBe(chart);
    fireEvent.keyDown(chart, { key: "ArrowRight" });
    expect(document.activeElement).toBe(all);
    fireEvent.keyDown(all, { key: "ArrowLeft" });
    expect(document.activeElement).toBe(chart);
    fireEvent.keyDown(chart, { key: "ArrowLeft" });
    expect(document.activeElement).toBe(save);
    fireEvent.keyDown(save, { key: "Escape" });
    expect(document.activeElement).toBe(box);
    fireEvent.keyDown(box, { key: "ArrowLeft" });
    expect(document.activeElement).toBe(save);

    // Up stays the prompt history's.
    box.focus();
    fireEvent.keyDown(box, { key: "ArrowUp" });
    expect(box.value).toBe("show me the orders");
  });

  it("shows no chips before the first message, where the numbered starters stay", async () => {
    render(<ChatPanel />);
    await openBox();
    expect(screen.getByTestId("chat-panel-suggestions")).toBeInTheDocument();
    expect(screen.queryByTestId("chat-panel-follow-ups")).toBeNull();
  });
});
