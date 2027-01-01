// Copyright (c) 2026 Kenneth Stott
// Canary: 3f3a2276-4a86-4066-a574-d20b75469cb6
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277 (amended 2026-12-16, DIALOGS AND POLLY), rule two: Polly's panel and her approval
// prompts sit above any open dialog. She takes focus and typing while it is open, and a click or a
// key inside her never counts against the dialog.

import { describe, it, expect, vi, beforeEach } from "vitest";
import { getDefaultZIndex, TextInput } from "@mantine/core";
import { render, screen, waitFor, fireEvent, within } from "../test-utils/render";
import { ChatPanel } from "../components/ChatPanel";
import { ModalLayout } from "../components/modal/ModalLayout";
import { FormFooter } from "../components/form/FormLayout";

vi.mock("../context/AuthContext", () => ({
  useAuth: () => ({
    role: { id: "analyst" },
    selectedRoles: [{ id: "analyst" }, { id: "org_admin" }],
    capabilities: [],
  }),
}));

const fetchMcpChatStatus = vi.fn();
vi.mock("../api/mcpChat", () => ({
  fetchMcpChatStatus: () => fetchMcpChatStatus(),
}));

beforeEach(() => {
  fetchMcpChatStatus.mockReset();
  fetchMcpChatStatus.mockResolvedValue({ configured: true, reason: "" });
});

function sseResponse(events: Record<string, unknown>[]): Response {
  const body = events.map((e) => `data: ${JSON.stringify(e)}\n\n`).join("");
  return new Response(body, { status: 200 });
}

const mutation = 'mutation { createSource(input: {id: "kaggle_x", type: "files"}) { success } }';
const call = { id: "m1", name: "admin_mutation", input: { mutation, summary: "Create kaggle_x." } };
const pendingChange = () =>
  sseResponse([
    {
      type: "awaiting_client_tools",
      assistant_content: [{ type: "tool_use", ...call }],
      server_tool_results: [],
      pending: [call],
    },
    { type: "done" },
  ]);

/** Polly beside an open form dialog, as App draws them: the panel docked, the dialog portaled. */
function PollyBesideDialog({ onClose }: { onClose: () => void }) {
  return (
    <>
      <ChatPanel />
      <ModalLayout opened onClose={onClose} title="New entity" data-testid="entity-dialog">
        <TextInput label="Name" data-testid="entity-name" />
        <FormFooter onSave={() => {}} onCancel={onClose} />
      </ModalLayout>
    </>
  );
}

const zOf = (el: HTMLElement): number => Number(el.style.zIndex);

describe("Polly above an open dialog (REQ-2277, amended 2026-12-16)", () => {
  it("her toggle and panel sit above the dialog's layer", async () => {
    render(<PollyBesideDialog onClose={() => {}} />);
    const dialogZ = Number(getDefaultZIndex("modal"));
    // The launcher is what is laid over the page; her toggle stands in it.
    expect(zOf(screen.getByTestId("polly-launcher"))).toBeGreaterThan(dialogZ);
    fireEvent.click(screen.getByTestId("chat-panel-toggle"));
    const panel = await screen.findByTestId("chat-panel");
    expect(zOf(panel)).toBeGreaterThan(dialogZ);
  });

  it("takes typing, a click and Escape without closing the dialog or losing its input", async () => {
    const onClose = vi.fn();
    render(<PollyBesideDialog onClose={onClose} />);
    fireEvent.change(await screen.findByTestId("entity-name"), { target: { value: "customer" } });
    fireEvent.click(screen.getByTestId("chat-panel-toggle"));
    const box = await screen.findByPlaceholderText(/Ask me a question/);

    fireEvent.mouseDown(box);
    fireEvent.click(box);
    box.focus();
    fireEvent.change(box, { target: { value: "what is an entity?" } });
    // Tab inside Polly stays with her: the dialog's focus trap moves focus only from its own edge.
    fireEvent.keyDown(box, { key: "Tab" });
    expect(document.activeElement).toBe(box);
    fireEvent.keyDown(box, { key: "Escape" });

    expect(onClose).not.toHaveBeenCalled();
    expect(box).toHaveValue("what is an entity?");
    expect(screen.getByTestId("entity-name")).toHaveValue("customer");
  });

  it("picks an emoji and takes Escape in the picker without closing the dialog (REQ-1795)", async () => {
    const onClose = vi.fn();
    render(<PollyBesideDialog onClose={onClose} />);
    fireEvent.click(screen.getByTestId("chat-panel-toggle"));
    const box = (await screen.findByPlaceholderText(/Ask me a question/)) as HTMLTextAreaElement;
    fireEvent.change(box, { target: { value: "ab" } });
    box.setSelectionRange(1, 1);

    fireEvent.click(screen.getByTestId("chat-panel-emoji"));
    const picker = await screen.findByTestId("chat-panel-emoji-picker");
    fireEvent.keyDown(picker, { key: "Escape" });
    fireEvent.click(screen.getByTestId("chat-panel-emoji"));
    const party = (await screen.findAllByTestId("emoji-option")).find(
      (o) => o.textContent === "🎉",
    );
    fireEvent.mouseDown(party!);
    fireEvent.click(party!);

    await waitFor(() => expect(box.value).toBe("a🎉b"));
    expect(onClose).not.toHaveBeenCalled();
    expect(screen.getByTestId("entity-dialog")).toBeInTheDocument();
  });

  it("her approval prompt sits above her and answering it leaves the dialog open", async () => {
    const onClose = vi.fn();
    vi.spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(pendingChange())
      .mockResolvedValueOnce(sseResponse([{ type: "text", text: "Left it." }, { type: "done" }]));
    render(<PollyBesideDialog onClose={onClose} />);
    fireEvent.change(await screen.findByTestId("entity-name"), { target: { value: "customer" } });
    fireEvent.click(screen.getByTestId("chat-panel-toggle"));
    const box = await screen.findByPlaceholderText(/Ask me a question/);
    fireEvent.change(box, { target: { value: "add the kaggle dataset" } });
    fireEvent.keyDown(box, { key: "Enter" });

    const detail = await screen.findByTestId("chat-confirm-detail");
    const prompt = detail.closest<HTMLElement>("[data-polly]");
    expect(prompt).not.toBeNull();
    const promptZ = Number(prompt!.style.getPropertyValue("--mb-z-index"));
    expect(promptZ).toBeGreaterThan(zOf(screen.getByTestId("chat-panel")));

    // Escape in the prompt answers the prompt only.
    fireEvent.keyDown(within(prompt!).getByRole("button", { name: /cancel/i }), { key: "Escape" });
    await waitFor(() => screen.getByText("Left it."));
    expect(screen.queryByTestId("chat-confirm-detail")).not.toBeInTheDocument();
    expect(onClose).not.toHaveBeenCalled();
    expect(screen.getByTestId("entity-dialog")).toBeInTheDocument();
    expect(screen.getByTestId("entity-name")).toHaveValue("customer");
  });
});
