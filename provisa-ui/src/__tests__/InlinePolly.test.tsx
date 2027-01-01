// Copyright (c) 2026 Kenneth Stott
// Canary: 6e1f4b83-a2c9-4d57-8e06-3b9c7d2a5f18
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2436: the inline Polly box shares her panel's conversation. An ask made while she answers
// waits its turn and then shows its own answer; an ask from an editor may not change the screen
// (navigate is refused for it); what she asks the reader while the panel is closed is still asked;
// Continue in Polly opens the panel on the exchange; a column's ask sends no row values.

import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { act, fireEvent, render, screen, waitFor, within } from "../test-utils/render";
import { ChatPanel } from "../components/ChatPanel";
import { InlinePollyStatus } from "../components/InlinePolly";
import { usePolly, type InlineAskRequest } from "../context/pollyState";
import { elementAnchor, lastCodeBlock } from "../components/inlinePollyReady";
import { ResultsGrid } from "../pages/sql/ResultsGrid";
import { useResultsGrid } from "../pages/sql/useResultsGrid";
import { removeStored } from "../lib/browserStorage";
import { promptHistoryKey } from "../hooks/usePromptHistory";

vi.mock("../context/AuthContext", () => ({
  useAuth: () => ({
    role: { id: "analyst" },
    selectedRoles: [{ id: "analyst" }],
    capabilities: ["chat"],
    givenName: null,
    familyName: null,
    displayName: "analyst",
    email: null,
    picture: null,
  }),
}));
vi.mock("../hooks/useCapability", () => ({ useCapability: () => true }));
const fetchMcpChatStatus = vi.fn();
vi.mock("../api/mcpChat", () => ({
  fetchMcpChatStatus: () => fetchMcpChatStatus(),
}));
const navigate = vi.hoisted(() => vi.fn());
vi.mock("react-router-dom", async (importOriginal) => ({
  ...(await importOriginal<typeof import("react-router-dom")>()),
  useNavigate: () => navigate,
}));

function sse(events: Record<string, unknown>[]): Response {
  return new Response(events.map((e) => `data: ${JSON.stringify(e)}\n\n`).join(""));
}

type Pending = {
  body: { messages: { role: string; content: unknown }[] };
  answer: (r: Response) => void;
};
let pending: Pending[];
let fetchMock: ReturnType<typeof vi.spyOn>;

beforeEach(() => {
  pending = [];
  navigate.mockReset();
  removeStored(promptHistoryKey());
  fetchMcpChatStatus.mockReset();
  fetchMcpChatStatus.mockResolvedValue({ configured: true, reason: null });
  fetchMock = vi.spyOn(globalThis, "fetch").mockImplementation(
    (_url, init) =>
      new Promise<Response>((resolve) => {
        pending.push({ body: JSON.parse((init as RequestInit).body as string), answer: resolve });
      }),
  );
});

afterEach(() => fetchMock.mockRestore());

const apply = { replace: vi.fn(() => null), insertBelow: vi.fn(() => null) };

/** A page spot that opens an inline box on itself, as an editor's trigger does. */
function Spot({ holdScreen = true }: { holdScreen?: boolean }) {
  const { askInline } = usePolly();
  const ask = (anchor: HTMLElement): InlineAskRequest => ({
    anchor: elementAnchor(anchor),
    returnFocus: () => anchor.focus(),
    actions: [{ label: "Fix", testId: "inline-polly-fix", prompt: "fix it" }],
    typed: (r) => r,
    apply,
    holdScreen,
  });
  return (
    <button data-testid="spot" onClick={(e) => askInline(ask(e.currentTarget))}>
      spot
    </button>
  );
}

const text = (t: string) => sse([{ type: "text", text: t }, { type: "done" }]);

describe("inline Polly shares her conversation (REQ-2436)", () => {
  it("an ask made while she answers waits, then shows its own answer", async () => {
    render(
      <>
        <ChatPanel />
        <InlinePollyStatus />
        <Spot />
      </>,
    );
    fireEvent.click(screen.getByTestId("chat-panel-toggle"));
    const prompt = await screen.findByPlaceholderText(/Ask me a question/);
    fireEvent.change(prompt, { target: { value: "first question" } });
    fireEvent.keyDown(prompt, { key: "Enter" });
    await waitFor(() => expect(pending).toHaveLength(1));

    fireEvent.click(screen.getByTestId("spot"));
    fireEvent.click(await screen.findByTestId("inline-polly-fix"));
    expect(await screen.findByTestId("inline-polly-queued")).toBeInTheDocument();
    expect(pending).toHaveLength(1);

    await act(async () => pending[0].answer(text("first answer")));
    await waitFor(() => expect(pending).toHaveLength(2));
    await act(async () => pending[1].answer(text("```sql\nSELECT 2\n```")));
    const answer = await screen.findByTestId("inline-polly-answer");
    expect(answer).toHaveTextContent("SELECT 2");
    expect(answer).not.toHaveTextContent("first answer");
    fireEvent.click(screen.getByTestId("inline-polly-replace"));
    expect(apply.replace).toHaveBeenCalledWith("SELECT 2");
  });

  it("refuses navigate for an ask from an editor, and tells her why", async () => {
    render(
      <>
        <ChatPanel />
        <InlinePollyStatus />
        <Spot />
      </>,
    );
    await waitFor(() => expect(fetchMcpChatStatus).toHaveBeenCalled());
    fireEvent.click(screen.getByTestId("spot"));
    fireEvent.click(await screen.findByTestId("inline-polly-fix"));
    await waitFor(() => expect(pending).toHaveLength(1));
    const call = { id: "n1", name: "navigate", input: { route: "/sql", state: { sql: "x" } } };
    await act(async () =>
      pending[0].answer(
        sse([
          {
            type: "awaiting_client_tools",
            assistant_content: [{ type: "tool_use", ...call }],
            server_tool_results: [],
            pending: [call],
          },
          { type: "done" },
        ]),
      ),
    );
    await waitFor(() => expect(pending).toHaveLength(2));
    expect(navigate).not.toHaveBeenCalled();
    const resumed = JSON.stringify(pending[1].body.messages.at(-1));
    expect(resumed).toContain('\\"success\\":false');
    expect(resumed).toContain("navigate is not available");
    // She gives the page's link instead, for the reader to choose.
    expect(resumed).toContain("(/relationships)");
    await act(async () => pending[1].answer(text("done")));
  });

  it("asks the reader to confirm a change while the panel is closed", async () => {
    render(
      <>
        <ChatPanel />
        <InlinePollyStatus />
        <Spot holdScreen={false} />
      </>,
    );
    await waitFor(() => expect(fetchMcpChatStatus).toHaveBeenCalled());
    fireEvent.click(screen.getByTestId("spot"));
    fireEvent.click(await screen.findByTestId("inline-polly-fix"));
    await waitFor(() => expect(pending).toHaveLength(1));
    const call = {
      id: "m1",
      name: "admin_mutation",
      input: { mutation: "mutation { x }", summary: "Make x." },
    };
    await act(async () =>
      pending[0].answer(
        sse([
          {
            type: "awaiting_client_tools",
            assistant_content: [{ type: "tool_use", ...call }],
            server_tool_results: [],
            pending: [call],
          },
          { type: "done" },
        ]),
      ),
    );
    expect(screen.queryByTestId("chat-panel")).toBeNull();
    expect(await screen.findByTestId("chat-confirm-detail")).toHaveTextContent("mutation { x }");
  });

  it("a confirm still reaches the reader after the box closed mid-turn", async () => {
    render(
      <>
        <ChatPanel />
        <InlinePollyStatus />
        <Spot holdScreen={false} />
      </>,
    );
    await waitFor(() => expect(fetchMcpChatStatus).toHaveBeenCalled());
    fireEvent.click(screen.getByTestId("spot"));
    fireEvent.click(await screen.findByTestId("inline-polly-fix"));
    await waitFor(() => expect(pending).toHaveLength(1));
    fireEvent.click(screen.getByTestId("inline-polly-close"));
    expect(screen.queryByTestId("inline-polly")).toBeNull();
    const call = {
      id: "m2",
      name: "admin_mutation",
      input: { mutation: "mutation { y }", summary: "Make y." },
    };
    await act(async () =>
      pending[0].answer(
        sse([
          {
            type: "awaiting_client_tools",
            assistant_content: [{ type: "tool_use", ...call }],
            server_tool_results: [],
            pending: [call],
          },
          { type: "done" },
        ]),
      ),
    );
    expect(await screen.findByTestId("chat-confirm-detail")).toHaveTextContent("mutation { y }");
  });

  it("a choice she asks while the panel is closed is shown over the page", async () => {
    render(
      <>
        <ChatPanel />
        <InlinePollyStatus />
        <Spot holdScreen={false} />
      </>,
    );
    await waitFor(() => expect(fetchMcpChatStatus).toHaveBeenCalled());
    fireEvent.click(screen.getByTestId("spot"));
    fireEvent.click(await screen.findByTestId("inline-polly-fix"));
    await waitFor(() => expect(pending).toHaveLength(1));
    const call = {
      id: "c1",
      name: "present_choice",
      input: { question: "Which one?", mode: "single", options: ["a", "b"] },
    };
    await act(async () =>
      pending[0].answer(
        sse([
          {
            type: "awaiting_client_tools",
            assistant_content: [{ type: "tool_use", ...call }],
            server_tool_results: [],
            pending: [call],
          },
          { type: "done" },
        ]),
      ),
    );
    expect(screen.queryByTestId("chat-panel")).toBeNull();
    expect(await screen.findByTestId("chat-panel-choice-modal")).toBeInTheDocument();
  });

  it("Continue in Polly opens her panel on the exchange", async () => {
    render(
      <>
        <ChatPanel />
        <InlinePollyStatus />
        <Spot />
      </>,
    );
    await waitFor(() => expect(fetchMcpChatStatus).toHaveBeenCalled());
    fireEvent.click(screen.getByTestId("spot"));
    fireEvent.click(await screen.findByTestId("inline-polly-fix"));
    await waitFor(() => expect(pending).toHaveLength(1));
    await act(async () => pending[0].answer(text("an answer")));
    fireEvent.click(await screen.findByTestId("inline-polly-continue"));
    const panel = await screen.findByTestId("chat-panel");
    expect(screen.queryByTestId("inline-polly")).toBeNull();
    const texts = within(panel)
      .getAllByTestId("chat-message")
      .map((m) => m.textContent ?? "");
    expect(texts).toHaveLength(2);
    expect(texts[0]).toContain("fix it");
    expect(texts[1]).toContain("an answer");
  });
});

function Grid() {
  const grid = useResultsGrid(
    [
      { pet: "Rex", price: 1500 },
      { pet: "Tom", price: 800 },
    ],
    ["pet", "price"],
    undefined,
    undefined,
    { pet: "varchar", price: "decimal(10,2)" },
  );
  return <ResultsGrid grid={grid} totalRowCount={2} pollyStatement="SELECT pet, price FROM pets" />;
}

describe("inline Polly on a result column (REQ-2436)", () => {
  it("Describe this column sends the column and statement, never a row's values", async () => {
    render(
      <>
        <ChatPanel />
        <InlinePollyStatus />
        <Grid />
      </>,
    );
    fireEvent.click(await screen.findByTestId("results-ask-polly-price"));
    const box = await screen.findByTestId("inline-polly");
    // Filter is finished by the reader in the request box.
    fireEvent.click(within(box).getByTestId("inline-polly-filter"));
    expect(within(box).getByTestId("inline-polly-request")).toHaveValue(
      'Filter the result on "price" to ',
    );
    fireEvent.click(within(box).getByTestId("inline-polly-describe"));
    await waitFor(() => expect(pending).toHaveLength(1));
    const asked = JSON.stringify(pending[0].body.messages.at(-1));
    expect(asked).toContain("price");
    expect(asked).toContain("SELECT pet, price FROM pets");
    expect(asked).not.toContain("Rex");
    expect(asked).not.toContain("1500");
    expect(within(box).queryByTestId("inline-polly-replace")).toBeNull();
    await act(async () => pending[0].answer(text("A price.")));
  });

  it("offers no Ask Polly on a grid that names no statement", async () => {
    function Bare() {
      const grid = useResultsGrid([{ pet: "Rex" }], ["pet"]);
      return <ResultsGrid grid={grid} totalRowCount={1} />;
    }
    render(
      <>
        <ChatPanel />
        <InlinePollyStatus />
        <Bare />
      </>,
    );
    await waitFor(() => expect(fetchMcpChatStatus).toHaveBeenCalled());
    expect(screen.queryByTestId("results-ask-polly-pet")).toBeNull();
  });
});

describe("lastCodeBlock", () => {
  it("takes the last fenced block, or none", () => {
    expect(lastCodeBlock("a\n```sql\nSELECT 1\n```\nthen\n```sql\nSELECT 2\n```")).toBe("SELECT 2");
    expect(lastCodeBlock("no code here")).toBeNull();
  });
});
