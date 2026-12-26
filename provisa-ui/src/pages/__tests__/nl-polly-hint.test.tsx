// Copyright (c) 2026 Kenneth Stott
// Canary: 4f8c2b6e-1d73-4a95-8e0b-c5d29a7f3e61
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2432: asking Ask in plain English for a similar question again offers a Polly hint, through
// the Ask page's own question box and button.

import { beforeEach, describe, expect, it, vi } from "vitest";
import { act, fireEvent, render, screen, waitFor } from "../../test-utils/render";
import { resetPollyHintsForTest } from "../../context/pollyHints";

vi.mock("../../context/AuthContext", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../context/AuthContext")>()),
  useAuth: () => ({
    capabilities: ["chat", "query_development"],
    role: { id: "analyst" },
    selectedRoles: [{ id: "analyst" }],
    actingRoles: "analyst",
    availableRoles: [{ id: "analyst" }],
    selectedRole: { id: "analyst" },
    derivedRoles: [],
    selectedDerivedRoles: [],
  }),
}));

const stream = vi.hoisted(() => ({ done: (_: string) => {} }));
const submitNlQuery = vi.hoisted(() => vi.fn());
vi.mock("../../api/admin", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../api/admin")>()),
  fetchNlMode: async () => ({ non_strict: false }),
  fetchNlExamples: async () => [],
  submitNlQuery,
  streamNlResult: (_job: string, _onBranch: unknown, onDone: (state: string) => void) => {
    stream.done = onDone;
    return () => {};
  },
}));

const fetchMcpChatStatus = vi.hoisted(() => vi.fn());
vi.mock("../../api/mcpChat", () => ({
  fetchMcpChatStatus: () => fetchMcpChatStatus(),
}));

import { NlPage } from "../NlPage";
import { ChatPanel } from "../../components/ChatPanel";

async function ask(question: string) {
  fireEvent.change(screen.getByTestId("nl-question-input"), { target: { value: question } });
  await act(async () => {
    fireEvent.click(screen.getByTestId("nl-submit-button"));
  });
  await waitFor(() => expect(submitNlQuery).toHaveBeenCalled());
  await act(async () => {
    stream.done("done");
  });
}

const mark = () => screen.queryByTestId("polly-hint-mark");

beforeEach(() => {
  localStorage.clear();
  sessionStorage.clear();
  resetPollyHintsForTest();
  submitNlQuery.mockReset();
  submitNlQuery.mockResolvedValue({ job_id: "j1" });
  fetchMcpChatStatus.mockReset();
  fetchMcpChatStatus.mockResolvedValue({ configured: true, reason: "" });
});

describe("Ask offers a Polly hint on a similar question asked again (REQ-2432)", () => {
  it("a first question shows nothing; a similar one asked again sparkles", async () => {
    render(
      <>
        <NlPage />
        <ChatPanel />
      </>,
    );
    await ask("How many pets per species?");
    await new Promise((r) => setTimeout(r, 20));
    expect(mark()).toBeNull();
    submitNlQuery.mockClear();
    await ask("how many pets for each species");
    await waitFor(() => expect(mark()?.getAttribute("data-hint")).toBe("ask-again"));
    expect(screen.getByTestId("polly-hint-announce").textContent).toBe(
      "Polly can work out this question with you, step by step.",
    );
  });

  it("a different question shows nothing", async () => {
    render(
      <>
        <NlPage />
        <ChatPanel />
      </>,
    );
    await ask("How many pets per species?");
    submitNlQuery.mockClear();
    await ask("List every customer in Ohio");
    await new Promise((r) => setTimeout(r, 20));
    expect(mark()).toBeNull();
  });
});
