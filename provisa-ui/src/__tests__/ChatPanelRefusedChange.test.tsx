// Copyright (c) 2026 Kenneth Stott
// Canary: b068e739-a36b-490b-9a7f-14c53389f7fd
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2114, issue 468: a change the server refused is shown as refused, with why, and the one that
// puts it right is confirmed with that reason.

import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApolloClient, gql } from "@apollo/client";
import { fireEvent, render, screen, waitFor } from "../test-utils/render";
import { ChatPanel } from "../components/ChatPanel";

vi.mock("../context/AuthContext", () => ({
  useAuth: () => ({
    capabilities: ["chat", "query_development"],
    role: { id: "analyst" },
    selectedRoles: [{ id: "analyst" }, { id: "org_admin" }],
  }),
}));

const fetchMcpChatStatus = vi.fn();
vi.mock("../api/mcpChat", () => ({
  fetchMcpChatStatus: () => fetchMcpChatStatus(),
}));

beforeEach(() => {
  fetchMcpChatStatus.mockReset();
});

function sseResponse(events: Record<string, unknown>[]): Response {
  const body = events.map((e) => `data: ${JSON.stringify(e)}\n\n`).join("");
  return new Response(body, { status: 200 });
}

describe("ChatPanel, a change the server refuses", () => {
  const mutation = 'mutation { createSource(input: {id: "kaggle_x", type: "files"}) { success } }';

  it("shows a refused change as refused, with why, and says so again when it is put right", async () => {
    fetchMcpChatStatus.mockResolvedValue({ configured: true, reason: "" });
    const refetchSpy = vi.spyOn(ApolloClient.prototype, "refetchQueries").mockResolvedValue([]);
    const corrected = mutation.replace("kaggle_x", "kaggle_y");
    const answer = (change: string, success: boolean, message: string) => ({
      request: { query: gql(change) },
      result: {
        data: { createSource: { __typename: "MutationResult", success, message } },
      },
    });
    const asking = (change: string, id: string) => {
      const input = { mutation: change, summary: "Create a source." };
      return sseResponse([
        { type: "tool_use", id, name: "admin_mutation", input, client: true },
        {
          type: "awaiting_client_tools",
          assistant_content: [{ type: "tool_use", id, name: "admin_mutation", input }],
          server_tool_results: [],
          pending: [{ id, name: "admin_mutation", input }],
        },
        { type: "done" },
      ]);
    };
    const told = (change: string) => change.replace("{ success }", "{ success message }");
    const fetched = vi
      .spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(asking(told(mutation), "m1"))
      .mockResolvedValueOnce(asking(told(corrected), "m2"))
      .mockResolvedValueOnce(sseResponse([{ type: "text", text: "Created." }, { type: "done" }]));

    render(<ChatPanel />, {
      mocks: [
        answer(told(mutation), false, "The id kaggle_x is taken"),
        answer(told(corrected), true, "Saved"),
      ],
    });
    fireEvent.click(screen.getByTestId("chat-panel-toggle"));
    const textarea = await screen.findByPlaceholderText(/Ask me a question/);
    fireEvent.change(textarea, { target: { value: "add the kaggle dataset" } });
    fireEvent.keyDown(textarea, { key: "Enter" });

    await screen.findByTestId("chat-confirm-detail");
    expect(screen.queryByTestId("chat-confirm-refused")).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Confirm" }));

    expect(await screen.findByTestId("chat-tool-refused")).toHaveTextContent(
      "Refused: The id kaggle_x is taken",
    );
    expect(await screen.findByTestId("chat-confirm-refused")).toHaveTextContent(
      "Refused last time: The id kaggle_x is taken",
    );
    fireEvent.click(screen.getByRole("button", { name: "Confirm" }));
    await waitFor(() => screen.getByText("Created."));
    const resumed = String(fetched.mock.calls[1][1]?.body);
    expect(resumed).toContain("The id kaggle_x is taken");
    expect(resumed).toContain('"is_error":true');
    refetchSpy.mockRestore();
  });
});
