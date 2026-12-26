// Copyright (c) 2026 Kenneth Stott
// Canary: 9c3aa923-210e-45cc-bc11-2ad52d09b735
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1795 (amended 2026-12-17, AVATARS AND EMOJI): every message in Polly's panel carries its
// author's avatar; an emoji picker beside the prompt box inserts at the caret; typed emoji are kept
// as written in the prompt sent and in the prompt history.

import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { render, screen, waitFor, fireEvent, within } from "../test-utils/render";
import { ChatPanel } from "../components/ChatPanel";
import { getStoredJson, removeStored } from "../lib/browserStorage";
import { promptHistoryKey } from "../hooks/usePromptHistory";

const auth = {
  role: { id: "analyst" },
  selectedRoles: [{ id: "analyst" }],
  capabilities: [] as string[],
  givenName: "Ada" as string | null,
  familyName: "Lovelace" as string | null,
  displayName: "ada99" as string | null,
  email: "ada@x.io" as string | null,
  picture: null as string | null,
};
vi.mock("../context/AuthContext", () => ({ useAuth: () => auth }));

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

let fetchMock: ReturnType<typeof vi.spyOn>;

beforeEach(() => {
  auth.picture = null;
  removeStored(promptHistoryKey());
  fetchMcpChatStatus.mockReset();
  fetchMcpChatStatus.mockResolvedValue({ configured: true, reason: "" });
  fetchMock = vi
    .spyOn(globalThis, "fetch")
    .mockImplementation(() => Promise.resolve(sseResponse("Hello 🦜 there")));
});

afterEach(() => {
  fetchMock.mockRestore();
});

async function openPrompt(): Promise<HTMLTextAreaElement> {
  fireEvent.click(screen.getByTestId("chat-panel-toggle"));
  return (await screen.findByPlaceholderText(/Ask me a question/)) as HTMLTextAreaElement;
}

async function sendPrompt(box: HTMLTextAreaElement, text: string) {
  fireEvent.change(box, { target: { value: text } });
  fireEvent.keyDown(box, { key: "Enter" });
  await waitFor(() => expect(screen.getAllByTestId("chat-message")).toHaveLength(2));
  await waitFor(() => expect(screen.getByText("Hello 🦜 there")).toBeInTheDocument());
}

describe("ChatPanel avatars", () => {
  it("shows the person's initials on their message and the parrot emoji on Polly's", async () => {
    render(<ChatPanel />);
    const box = await openPrompt();
    await sendPrompt(box, "hi");

    const [mine, polly] = screen.getAllByTestId("chat-message");
    const myAvatar = within(mine).getByTestId("chat-avatar");
    expect(myAvatar).toHaveAttribute("data-author-kind", "person");
    expect(myAvatar).toHaveTextContent("AL");
    const pollyAvatar = within(polly).getByTestId("chat-avatar");
    expect(pollyAvatar).toHaveAttribute("data-author-kind", "polly");
    expect(pollyAvatar).toHaveTextContent("🦜");
    expect(pollyAvatar.querySelector('svg[data-icon="parrot-head"]')).toBeNull();
  });

  it("shows the person's sign-in picture when the session has one", async () => {
    auth.picture = "https://example.test/ada.png";
    render(<ChatPanel />);
    const box = await openPrompt();
    await sendPrompt(box, "hi");

    const [mine] = screen.getAllByTestId("chat-message");
    const img = within(mine).getByTestId("chat-avatar").querySelector("img");
    expect(img).toHaveAttribute("src", "https://example.test/ada.png");
  });
});

describe("ChatPanel emoji", () => {
  it("inserts a picked emoji at the caret", async () => {
    render(<ChatPanel />);
    const box = await openPrompt();
    fireEvent.change(box, { target: { value: "ab" } });
    box.setSelectionRange(1, 1);

    fireEvent.click(screen.getByTestId("chat-panel-emoji"));
    const options = await screen.findAllByTestId("emoji-option");
    const party = options.find((o) => o.textContent === "🎉");
    expect(party).toBeDefined();
    fireEvent.click(party!);

    await waitFor(() => expect(box.value).toBe("a🎉b"));
    expect(box.selectionStart).toBe(1 + "🎉".length);
  });

  it("keeps typed emoji as written in the prompt sent and in the history", async () => {
    const typed = "Hi 👩‍💻 ❤️ 🦜";
    render(<ChatPanel />);
    const box = await openPrompt();
    await sendPrompt(box, typed);

    const body = JSON.parse((fetchMock.mock.calls[0][1] as RequestInit).body as string);
    expect(body.messages.at(-1).content).toBe(typed);
    expect(getStoredJson<string[]>(promptHistoryKey())).toEqual([typed]);
    const [mine] = screen.getAllByTestId("chat-message");
    expect(mine).toHaveTextContent(typed);
  });
});
