// Copyright (c) 2026 Kenneth Stott
// Canary: ea096a47-0db6-47f8-b7dd-ac76ed808cb3
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277 (amended 2026-12-21, DIALOGS BESIDE POLLY): while Polly's panel is open every dialog lays
// out in the space beside it. jsdom lays nothing out, so the dialog's box is worked out here from
// the app's own rule (App.css) and the room Polly's panel says it takes; the e2e
// (e2e/dialogs-beside-polly.spec.ts) measures the same in a browser.

import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { Text } from "@mantine/core";
import { fireEvent, render, screen, waitFor } from "../../../test-utils/render";
import { ChatPanel } from "../../ChatPanel";
import { SourceTypePicker } from "../../SourceTypePicker";
import { ModalLayout } from "../ModalLayout";

vi.mock("../../../context/AuthContext", () => ({
  useAuth: () => ({ role: { id: "analyst" }, selectedRoles: [{ id: "analyst" }] }),
}));
vi.mock("../../../api/mcpChat", () => ({
  fetchMcpChatStatus: () => Promise.resolve({ configured: true, reason: "" }),
}));

const APP_CSS = readFileSync(resolve(__dirname, "../../../App.css"), "utf8");
const WINDOW = 1280;

let sheet: HTMLStyleElement;
beforeEach(() => {
  localStorage.clear();
  sheet = document.createElement("style");
  sheet.textContent = APP_CSS;
  document.head.append(sheet);
});
afterEach(() => sheet.remove());

/** The px the space a dialog lays out in ends at, in a window WINDOW wide. */
function rightEdgeOf(testId: string): number {
  const inner = screen.getByTestId(testId).querySelector<HTMLElement>(".mantine-Modal-inner");
  if (inner === null) throw new Error(`${testId} has no layout box`);
  const width = getComputedStyle(inner).width;
  const room = getComputedStyle(document.documentElement).getPropertyValue("--polly-room").trim();
  const px = /^calc\(100% - (.+)\)$/.exec(width.replace("var(--polly-room)", room));
  if (px === null) throw new Error(`the dialog makes no room for Polly: width "${width}"`);
  return WINDOW - parseFloat(px[1]);
}

const panelWidth = (): number => parseFloat(screen.getByTestId("chat-panel").style.flexBasis);

describe("a dialog beside Polly (REQ-2277, amended 2026-12-21)", () => {
  it("ends left of her open panel, follows its width, and takes the window when she closes", async () => {
    render(
      <>
        <ChatPanel />
        <ModalLayout opened onClose={() => {}} title="View" size="90vw" data-testid="dialog">
          <Text>Body</Text>
        </ModalLayout>
      </>,
    );
    await screen.findByText("Body");
    expect(rightEdgeOf("dialog")).toBe(WINDOW);

    fireEvent.click(screen.getByTestId("chat-panel-toggle"));
    await screen.findByTestId("chat-panel");
    expect(panelWidth()).toBeGreaterThan(0);
    expect(rightEdgeOf("dialog")).toBe(WINDOW - panelWidth());

    const before = panelWidth();
    fireEvent.keyDown(screen.getByTestId("chat-panel-resize-handle"), { key: "ArrowLeft" });
    expect(panelWidth()).not.toBe(before);
    expect(rightEdgeOf("dialog")).toBe(WINDOW - panelWidth());

    fireEvent.click(screen.getByTestId("chat-panel-close"));
    await waitFor(() => expect(screen.queryByTestId("chat-panel")).not.toBeInTheDocument());
    expect(rightEdgeOf("dialog")).toBe(WINDOW);
  });

  it("covers the source type picker", async () => {
    render(
      <>
        <ChatPanel />
        <SourceTypePicker opened onClose={() => {}} groups={[]} value="" onPick={() => {}} />
      </>,
    );
    await screen.findByTestId("source-type-picker-search");
    fireEvent.click(screen.getByTestId("chat-panel-toggle"));
    await screen.findByTestId("chat-panel");
    expect(rightEdgeOf("source-type-picker")).toBe(WINDOW - panelWidth());
  });

  it("her panel's background is the page's, which is opaque in light and dark", async () => {
    render(<ChatPanel />);
    fireEvent.click(screen.getByTestId("chat-panel-toggle"));
    const panel = await screen.findByTestId("chat-panel");
    expect(panel.style.background).toBe("var(--bg)");
    const tokens = readFileSync(resolve(__dirname, "../../../theme/tokens.css"), "utf8");
    const values = [...tokens.matchAll(/--bg:\s*([^;]+);/g)].map((m) => m[1]);
    expect(values).toHaveLength(2);
    for (const v of values) expect(v).toMatch(/^#[0-9a-f]{6}$/i);
  });
});
