// Copyright (c) 2026 Kenneth Stott
// Canary: c8ed590a-9a44-4b72-b195-f3a61caadf11
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1795 (amended 2026-12-17): Polly's prompt box keeps a shell-style history of the prompts sent,
// saved per viewer in the browser (newest last, at most 200; an identical repeat of the newest is
// not added twice). Up with the caret on the first line steps back; Down with the caret on the last
// line steps forward and, past the newest, returns the draft being typed.

import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { render, screen, waitFor, fireEvent } from "../test-utils/render";
import { ChatPanel } from "../components/ChatPanel";
import { getStoredJson, removeStored, setStored } from "../lib/browserStorage";
import { PROMPT_HISTORY_LIMIT, promptHistoryKey } from "../hooks/usePromptHistory";

vi.mock("../context/AuthContext", () => ({
  useAuth: () => ({
    role: { id: "analyst" },
    selectedRoles: [{ id: "analyst" }],
    capabilities: [],
  }),
}));

const fetchMcpChatStatus = vi.fn();
vi.mock("../api/mcpChat", () => ({
  fetchMcpChatStatus: () => fetchMcpChatStatus(),
}));
vi.mock("../mcp/readBack", () => ({
  readBack: async () => ({ shown: true, screen: null }),
}));

function sseResponse(): Response {
  const body = [{ type: "text", text: "ok" }, { type: "done" }]
    .map((e) => `data: ${JSON.stringify(e)}\n\n`)
    .join("");
  return new Response(body, { status: 200 });
}

let fetchMock: ReturnType<typeof vi.spyOn>;

beforeEach(() => {
  removeStored(promptHistoryKey());
  fetchMcpChatStatus.mockReset();
  fetchMcpChatStatus.mockResolvedValue({ configured: true, reason: "" });
  fetchMock = vi
    .spyOn(globalThis, "fetch")
    .mockImplementation(() => Promise.resolve(sseResponse()));
});

afterEach(() => {
  fetchMock.mockRestore();
});

async function openPrompt(): Promise<HTMLTextAreaElement> {
  fireEvent.click(screen.getByTestId("chat-panel-toggle"));
  return (await screen.findByPlaceholderText(/Ask me a question/)) as HTMLTextAreaElement;
}

async function sendPrompt(box: HTMLTextAreaElement, text: string) {
  const calls = fetchMock.mock.calls.length;
  fireEvent.change(box, { target: { value: text } });
  fireEvent.keyDown(box, { key: "Enter" });
  await waitFor(() => expect(fetchMock.mock.calls.length).toBe(calls + 1));
  await waitFor(() => expect(box).not.toBeDisabled());
}

/** Type `text` with the caret at `caret` (the end when omitted). */
function typeDraft(box: HTMLTextAreaElement, text: string, caret = text.length) {
  fireEvent.change(box, { target: { value: text } });
  box.setSelectionRange(caret, caret);
}

/** Press an arrow; true when the box handled it (the browser's caret move was prevented). */
function press(box: HTMLTextAreaElement, key: "ArrowUp" | "ArrowDown"): boolean {
  return !fireEvent.keyDown(box, { key });
}

const saved = () => getStoredJson<string[]>(promptHistoryKey());

describe("Polly prompt history (REQ-1795)", () => {
  it("steps back with Up and forward with Down through the prompts sent", async () => {
    render(<ChatPanel />);
    const box = await openPrompt();
    await sendPrompt(box, "first question");
    await sendPrompt(box, "second question");

    expect(press(box, "ArrowUp")).toBe(true);
    expect(box.value).toBe("second question");
    expect(press(box, "ArrowUp")).toBe(true);
    expect(box.value).toBe("first question");
    // At the oldest, Up stays there.
    press(box, "ArrowUp");
    expect(box.value).toBe("first question");
    expect(press(box, "ArrowDown")).toBe(true);
    expect(box.value).toBe("second question");
  });

  it("returns the draft being typed when Down steps past the newest", async () => {
    render(<ChatPanel />);
    const box = await openPrompt();
    await sendPrompt(box, "sent before");

    typeDraft(box, "half typed");
    press(box, "ArrowUp");
    expect(box.value).toBe("sent before");
    press(box, "ArrowDown");
    expect(box.value).toBe("half typed");
  });

  it("keeps the history across a remount (a reload or a new session)", async () => {
    const first = render(<ChatPanel />);
    await sendPrompt(await openPrompt(), "remember me");
    first.unmount();

    render(<ChatPanel />);
    const box = await openPrompt();
    press(box, "ArrowUp");
    expect(box.value).toBe("remember me");
  });

  it("keeps at most 200 prompts, dropping the oldest", async () => {
    const full = Array.from({ length: PROMPT_HISTORY_LIMIT }, (_, i) => `p${i + 1}`);
    setStored(promptHistoryKey(), JSON.stringify(full));
    render(<ChatPanel />);
    await sendPrompt(await openPrompt(), "the newest");

    expect(PROMPT_HISTORY_LIMIT).toBe(200);
    const history = saved();
    expect(history).toHaveLength(200);
    expect(history?.[0]).toBe("p2");
    expect(history?.at(-1)).toBe("the newest");
  });

  it("does not add an identical repeat of the newest twice", async () => {
    render(<ChatPanel />);
    const box = await openPrompt();
    await sendPrompt(box, "again");
    await sendPrompt(box, "again");

    expect(saved()).toEqual(["again"]);
  });

  it("leaves Up to the caret when it is not on the first line", async () => {
    setStored(promptHistoryKey(), JSON.stringify(["earlier"]));
    render(<ChatPanel />);
    const box = await openPrompt();

    typeDraft(box, "line one\nline two");
    expect(press(box, "ArrowUp")).toBe(false);
    expect(box.value).toBe("line one\nline two");
  });

  it("leaves Down to the caret when it is not on the last line", async () => {
    setStored(promptHistoryKey(), JSON.stringify(["top\nbottom"]));
    render(<ChatPanel />);
    const box = await openPrompt();

    press(box, "ArrowUp");
    expect(box.value).toBe("top\nbottom");
    box.setSelectionRange(0, 0);
    expect(press(box, "ArrowDown")).toBe(false);
    expect(box.value).toBe("top\nbottom");
  });

  it("still sends on Enter and leaves Shift+Enter to the box", async () => {
    render(<ChatPanel />);
    const box = await openPrompt();
    typeDraft(box, "one line");
    expect(fireEvent.keyDown(box, { key: "Enter", shiftKey: true })).toBe(true);
    expect(fetchMock).not.toHaveBeenCalled();
    await sendPrompt(box, "sent with Enter");
    expect(saved()).toEqual(["sent with Enter"]);
  });
});
