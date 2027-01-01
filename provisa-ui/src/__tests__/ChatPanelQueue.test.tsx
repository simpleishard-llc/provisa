// Copyright (c) 2026 Kenneth Stott
// Canary: 123380dc-2265-4de8-be9c-3a9c293951ff
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1795 (amended 2026-12-17, STOP AND QUEUED PROMPTS): while Polly answers, Stop is a square
// icon button with its label as tooltip and aria-label in the prompt box's corner, and the prompt
// box stays usable: a prompt sent meanwhile is queued, shown as queued, and sent when her answer
// ends; a queued prompt can be edited or removed before then; Stop leaves the queue in place.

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
    givenName: null,
    familyName: null,
    displayName: "analyst",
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

function sseResponse(text: string): Response {
  const body = [{ type: "text", text }, { type: "done" }]
    .map((e) => `data: ${JSON.stringify(e)}\n\n`)
    .join("");
  return new Response(body, { status: 200 });
}

/** Each POST waits until the test answers it (or Stop aborts it). */
type Pending = {
  body: { messages: { role: string; content: unknown }[] };
  answer: (t: string) => void;
};
let pending: Pending[];
let fetchMock: ReturnType<typeof vi.spyOn>;

beforeEach(() => {
  pending = [];
  removeStored(promptHistoryKey());
  fetchMcpChatStatus.mockReset();
  fetchMcpChatStatus.mockResolvedValue({ configured: true, reason: "" });
  fetchMock = vi.spyOn(globalThis, "fetch").mockImplementation(
    (_url, init) =>
      new Promise<Response>((resolve, reject) => {
        const signal = (init as RequestInit).signal;
        signal?.addEventListener("abort", () => reject(new DOMException("aborted", "AbortError")));
        pending.push({
          body: JSON.parse((init as RequestInit).body as string),
          answer: (t: string) => resolve(sseResponse(t)),
        });
      }),
  );
});

afterEach(() => {
  fetchMock.mockRestore();
});

async function openPrompt(): Promise<HTMLTextAreaElement> {
  fireEvent.click(screen.getByTestId("chat-panel-toggle"));
  return (await screen.findByPlaceholderText(/Ask me a question/)) as HTMLTextAreaElement;
}

function type(box: HTMLTextAreaElement, text: string) {
  fireEvent.change(box, { target: { value: text } });
  fireEvent.keyDown(box, { key: "Enter" });
}

async function startAnswer(): Promise<HTMLTextAreaElement> {
  const box = await openPrompt();
  type(box, "first question");
  await waitFor(() => expect(pending).toHaveLength(1));
  return box;
}

describe("ChatPanel — Stop icon and queued prompts", () => {
  it("shows Stop as an icon button with a label while Polly answers, and keeps the box usable", async () => {
    render(<ChatPanel />);
    const box = await startAnswer();

    const stop = await screen.findByTestId("chat-panel-stop");
    expect(stop).toHaveAccessibleName("Stop");
    expect(stop.querySelector("svg")).not.toBeNull();
    expect(stop.textContent).toBe("");
    expect(box).not.toBeDisabled();
    expect(screen.getByTestId("chat-panel-send")).toHaveTextContent("Send");

    pending[0].answer("done");
    await waitFor(() => expect(screen.queryByTestId("chat-panel-stop")).toBeNull());
  });

  it("queues a prompt sent while she answers and sends it when her answer ends", async () => {
    render(<ChatPanel />);
    const box = await startAnswer();

    type(box, "second question");
    const queued = await screen.findByTestId("chat-panel-queued");
    expect(queued).toHaveTextContent("second question");
    expect(box.value).toBe("");
    expect(pending).toHaveLength(1);

    pending[0].answer("first answer");
    await waitFor(() => expect(pending).toHaveLength(2));
    const sent = pending[1].body.messages;
    expect(sent.at(-1)).toEqual({ role: "user", content: "second question" });
    expect(sent.map((m) => m.content)).toContain("first answer");
    expect(screen.queryByTestId("chat-panel-queued")).toBeNull();
  });

  it("sends a queued prompt as edited", async () => {
    render(<ChatPanel />);
    const box = await startAnswer();
    type(box, "second question");
    const queued = await screen.findByTestId("chat-panel-queued");

    fireEvent.click(within(queued).getByTestId("chat-panel-queued-edit"));
    const editor = within(queued).getByTestId("chat-panel-queued-editor") as HTMLTextAreaElement;
    fireEvent.change(editor, { target: { value: "edited question" } });
    fireEvent.keyDown(editor, { key: "Enter" });
    await waitFor(() =>
      expect(screen.getByTestId("chat-panel-queued")).toHaveTextContent("edited question"),
    );

    pending[0].answer("first answer");
    await waitFor(() => expect(pending).toHaveLength(2));
    expect(pending[1].body.messages.at(-1)).toEqual({ role: "user", content: "edited question" });
  });

  it("drops a removed queued prompt", async () => {
    render(<ChatPanel />);
    const box = await startAnswer();
    type(box, "second question");
    const queued = await screen.findByTestId("chat-panel-queued");

    fireEvent.click(within(queued).getByTestId("chat-panel-queued-remove"));
    expect(screen.queryByTestId("chat-panel-queued")).toBeNull();

    pending[0].answer("first answer");
    await waitFor(() => expect(screen.getByText("first answer")).toBeInTheDocument());
    expect(pending).toHaveLength(1);
  });

  it("leaves the queue in place on Stop", async () => {
    render(<ChatPanel />);
    const box = await startAnswer();
    type(box, "second question");
    await screen.findByTestId("chat-panel-queued");

    fireEvent.click(screen.getByTestId("chat-panel-stop"));
    await waitFor(() => expect(screen.queryByTestId("chat-panel-stop")).toBeNull());
    expect(screen.getByTestId("chat-panel-queued")).toHaveTextContent("second question");
    expect(pending).toHaveLength(1);
    expect(box).toHaveFocus();

    // Kept, it is sent on request once she is idle.
    fireEvent.click(
      within(screen.getByTestId("chat-panel-queued")).getByTestId("chat-panel-queued-send"),
    );
    await waitFor(() => expect(pending).toHaveLength(2));
    expect(pending[1].body.messages.at(-1)).toEqual({ role: "user", content: "second question" });
    expect(screen.queryByTestId("chat-panel-queued")).toBeNull();
  });
});
