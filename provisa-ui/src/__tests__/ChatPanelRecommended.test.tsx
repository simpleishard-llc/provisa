// Copyright (c) 2026 Kenneth Stott
// Canary: 6554a156-c478-45f9-9325-5f2a74434cb3
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1816 (amended 2026-12-17): when Polly recommends some of the options she offers, they
// arrive already selected; the user submits as is or changes the selection.

import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, waitFor, fireEvent } from "../test-utils/render";
import { ChatPanel } from "../components/ChatPanel";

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

function sseResponse(events: Record<string, unknown>[]): Response {
  const body = events.map((e) => `data: ${JSON.stringify(e)}\n\n`).join("");
  return new Response(body, { status: 200 });
}

beforeEach(() => {
  fetchMcpChatStatus.mockReset();
});

describe("ChatPanel — recommended options arrive selected (REQ-1816)", () => {
  const ask = async (input: Record<string, unknown>) => {
    fetchMcpChatStatus.mockResolvedValue({ configured: true, reason: "" });
    const choice = { id: "c1", name: "present_choice", input };
    const fetchMock = vi
      .spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(
        sseResponse([
          {
            type: "awaiting_client_tools",
            assistant_content: [{ type: "tool_use", ...choice }],
            server_tool_results: [],
            pending: [choice],
          },
          { type: "done" },
        ]),
      )
      .mockResolvedValueOnce(sseResponse([{ type: "text", text: "Tagged." }, { type: "done" }]));
    render(<ChatPanel />);
    fireEvent.click(screen.getByTestId("chat-panel-toggle"));
    const textarea = await screen.findByPlaceholderText(/Ask me a question/);
    fireEvent.change(textarea, { target: { value: "tag these" } });
    fireEvent.keyDown(textarea, { key: "Enter" });
    await screen.findByTestId("chat-panel-choice-modal");
    return fetchMock;
  };
  const answerOf = (fetchMock: ReturnType<typeof vi.spyOn>) => {
    const resumed = JSON.parse((fetchMock.mock.calls[1][1] as RequestInit).body as string);
    return JSON.parse(resumed.messages.at(-1).content[0].content);
  };

  it("ticks the recommended options of a multi-select and submits them unchanged", async () => {
    const fetchMock = await ask({
      question: "Which terms apply?",
      mode: "multi",
      options: ["cash transaction", "transaction in currency", "wire transfer"],
      recommended: ["cash transaction", "transaction in currency"],
    });
    expect(screen.getByLabelText("cash transaction")).toBeChecked();
    expect(screen.getByLabelText("transaction in currency")).toBeChecked();
    expect(screen.getByLabelText("wire transfer")).not.toBeChecked();
    fireEvent.click(screen.getByText("Submit"));
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(2));
    expect(answerOf(fetchMock)).toEqual({
      success: true,
      message: "Answered.",
      selected: ["cash transaction", "transaction in currency"],
    });
    fetchMock.mockRestore();
  });

  it("chooses the recommended option of a single choice and submits it unchanged", async () => {
    const fetchMock = await ask({
      question: "Which table?",
      mode: "single",
      options: ["pet_store.pets", "shelter.animal_breeds"],
      recommended: ["shelter.animal_breeds"],
    });
    expect(screen.getByLabelText("shelter.animal_breeds")).toBeChecked();
    expect(screen.getByLabelText("pet_store.pets")).not.toBeChecked();
    fireEvent.click(screen.getByText("Submit"));
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(2));
    expect(answerOf(fetchMock)).toEqual({
      success: true,
      message: "Answered.",
      selected: "shelter.animal_breeds",
    });
    fetchMock.mockRestore();
  });

  it("refuses a recommended value that is not one of the options", async () => {
    fetchMcpChatStatus.mockResolvedValue({ configured: true, reason: "" });
    const choice = {
      id: "c1",
      name: "present_choice",
      input: {
        question: "Which table?",
        mode: "single",
        options: ["pet_store.pets"],
        recommended: ["pets"],
      },
    };
    const fetchMock = vi
      .spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(
        sseResponse([
          {
            type: "awaiting_client_tools",
            assistant_content: [{ type: "tool_use", ...choice }],
            server_tool_results: [],
            pending: [choice],
          },
          { type: "done" },
        ]),
      )
      .mockResolvedValueOnce(sseResponse([{ type: "text", text: "Retrying." }, { type: "done" }]));
    render(<ChatPanel />);
    fireEvent.click(screen.getByTestId("chat-panel-toggle"));
    const textarea = await screen.findByPlaceholderText(/Ask me a question/);
    fireEvent.change(textarea, { target: { value: "profile pets" } });
    fireEvent.keyDown(textarea, { key: "Enter" });
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(2));
    expect(answerOf(fetchMock).success).toBe(false);
    expect(answerOf(fetchMock).message).toContain("not one of the options");
    expect(screen.queryByTestId("chat-panel-choice-modal")).toBeNull();
    fetchMock.mockRestore();
  });
});
