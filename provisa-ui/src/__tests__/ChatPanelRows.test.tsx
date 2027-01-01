// Copyright (c) 2026 Kenneth Stott
// Canary: 3f0b6a8e-6d2c-4b51-9e7a-1c4d2f8a9b07
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1795 (amended 2026-12-19, POLLY ROWS AND HEAD): a Polly message with no text and nothing
// attached (a step that only ran tools) draws no row; while she is still answering, one row shows
// her working mark. Consecutive messages from the same author show the avatar once, on the first.

import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { render, screen, waitFor, fireEvent, within } from "../test-utils/render";
import { ChatPanel } from "../components/ChatPanel";
import { removeStored } from "../lib/browserStorage";
import { promptHistoryKey } from "../hooks/usePromptHistory";

vi.mock("../context/AuthContext", () => ({
  useAuth: () => ({
    role: { id: "analyst" },
    selectedRoles: [{ id: "analyst" }],
    capabilities: [],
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

/** A pause for client tools with none pending: the round ran only server tools. */
const TOOL_ONLY_ROUND: Ev = {
  type: "awaiting_client_tools",
  pending: [],
  assistant_content: [{ type: "tool_use", id: "t1", name: "search_catalog", input: {} }],
  server_tool_results: [{ type: "tool_result", tool_use_id: "t1", content: "[]" }],
};

function sse(events: Ev[]): Response {
  return new Response(events.map((e) => `data: ${JSON.stringify(e)}\n\n`).join(""), {
    status: 200,
  });
}

/** Each POST waits until the test answers it with a round's events. */
let pending: ((events: Ev[]) => void)[];
let fetchMock: ReturnType<typeof vi.spyOn>;

beforeEach(() => {
  pending = [];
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

async function ask(text: string) {
  fireEvent.click(screen.getByTestId("chat-panel-toggle"));
  const box = (await screen.findByPlaceholderText(/Ask me a question/)) as HTMLTextAreaElement;
  fireEvent.change(box, { target: { value: text } });
  fireEvent.keyDown(box, { key: "Enter" });
}

async function answerRound(n: number, events: Ev[]) {
  await waitFor(() => expect(pending).toHaveLength(n));
  pending[n - 1](events);
}

const rows = () => screen.getAllByTestId("chat-message");

describe("ChatPanel rows", () => {
  it("draws no row for a step that only ran tools", async () => {
    render(<ChatPanel />);
    await ask("what tables are there?");
    await answerRound(1, [TOOL_ONLY_ROUND]);
    await answerRound(2, [{ type: "text", text: "Here it is" }, { type: "done" }]);
    await waitFor(() => expect(screen.getByText("Here it is")).toBeInTheDocument());
    await waitFor(() => expect(screen.queryByTestId("chat-panel-stop")).toBeNull());

    expect(rows()).toHaveLength(2);
    const [mine, polly] = rows();
    expect(mine).toHaveTextContent("what tables are there?");
    expect(polly).toHaveTextContent("Here it is");
    expect(within(polly).getByTestId("chat-avatar")).toHaveAttribute("data-author-kind", "polly");
  });

  it("shows one row with the working mark while Polly is still answering", async () => {
    render(<ChatPanel />);
    await ask("what tables are there?");
    await waitFor(() => expect(pending).toHaveLength(1));

    expect(rows()).toHaveLength(2);
    expect(within(rows()[1]).getByTestId("chat-working-mark")).toBeInTheDocument();

    // The tool-only round ends and the next one is still pending: still one working row.
    pending[0]([TOOL_ONLY_ROUND]);
    await waitFor(() => expect(pending).toHaveLength(2));
    expect(rows()).toHaveLength(2);
    expect(within(rows()[1]).getByTestId("chat-working-mark")).toBeInTheDocument();
    expect(within(rows()[1]).getByTestId("chat-avatar")).toHaveAttribute(
      "data-author-kind",
      "polly",
    );
  });

  it("shows the avatar once on consecutive messages by one author, keeping the column", async () => {
    render(<ChatPanel />);
    await ask("what tables are there?");
    await answerRound(1, [{ type: "text", text: "Looking" }, TOOL_ONLY_ROUND]);
    await answerRound(2, [TOOL_ONLY_ROUND]);
    await answerRound(3, [{ type: "text", text: "Here it is" }, { type: "done" }]);
    await waitFor(() => expect(screen.getByText("Here it is")).toBeInTheDocument());
    await waitFor(() => expect(screen.queryByTestId("chat-panel-stop")).toBeNull());

    expect(rows()).toHaveLength(3);
    const [mine, first, second] = rows();
    expect(within(mine).getByTestId("chat-avatar")).toHaveAttribute("data-author-kind", "person");
    expect(within(first).getByTestId("chat-avatar")).toHaveAttribute("data-author-kind", "polly");
    expect(within(second).queryByTestId("chat-avatar")).toBeNull();
    // The spacer keeps exactly the avatar's width (REQ-1795, amended 2026-12-20: larger avatars),
    // so the text column of every row lines up.
    const spacer = within(second).getByTestId("chat-avatar-spacer");
    const avatarSize = within(first)
      .getByTestId("chat-avatar")
      .style.getPropertyValue("--avatar-size");
    expect(avatarSize).toBe("calc(2.375rem * var(--mantine-scale))");
    expect(spacer.style.width).toBe(avatarSize);
    expect(spacer.style.minWidth).toBe(avatarSize);
  });
});
