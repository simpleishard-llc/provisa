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
import { act, fireEvent, render, screen, waitFor } from "../../../test-utils/render";
import { ChatPanel } from "../../ChatPanel";
import { SourceTypePicker } from "../../SourceTypePicker";
import { ModalLayout } from "../ModalLayout";

vi.mock("../../../context/AuthContext", () => ({
  useAuth: () => ({
    role: { id: "analyst" },
    selectedRoles: [{ id: "analyst" }],
    capabilities: [],
  }),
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

/** What must be left beside her, and her least and most (ChatPanel). */
const LEFT_FREE = 480;
const LEAST = 320;
const MOST = 900;

const ownWindow = window.innerWidth;
function resizeWindow(width: number): void {
  window.innerWidth = width;
  act(() => void window.dispatchEvent(new Event("resize")));
}

/** Drags her left edge to `x`; jsdom lays nothing out, so her right edge is put at the window's. */
function dragEdgeTo(x: number): void {
  vi.spyOn(screen.getByTestId("chat-panel"), "getBoundingClientRect").mockReturnValue(
    new DOMRect(window.innerWidth - panelWidth(), 0, panelWidth(), 800),
  );
  fireEvent.pointerDown(screen.getByTestId("chat-panel-resize-handle"));
  fireEvent(window, new MouseEvent("pointermove", { clientX: x }));
  fireEvent(window, new MouseEvent("pointerup"));
}

const room = (): string => document.documentElement.style.getPropertyValue("--polly-room");

describe("Polly's width leaves room for the page and its dialogs (REQ-2277)", () => {
  afterEach(() => {
    window.innerWidth = ownWindow;
  });

  async function openAt(width: number) {
    window.innerWidth = width;
    const view = render(<ChatPanel />);
    fireEvent.click(screen.getByTestId("chat-panel-toggle"));
    await screen.findByTestId("chat-panel");
    return view;
  }
  const expectWidth = (width: number) => {
    expect(panelWidth()).toBe(width);
    expect(room()).toBe(`${width}px`);
  };

  it("a drag stops where 480px are left, and at her most in a wide window", async () => {
    await openAt(1280);
    dragEdgeTo(10);
    expectWidth(1280 - LEFT_FREE);
    resizeWindow(1900);
    // The drag kept what it reached: a wider window alone does not widen her past it.
    expectWidth(1280 - LEFT_FREE);
    dragEdgeTo(10);
    expectWidth(MOST);
  });

  it("a kept width over the cap is drawn at the cap and grows back with the window", async () => {
    const view = await openAt(1900);
    dragEdgeTo(10);
    expectWidth(MOST);
    resizeWindow(1280);
    expectWidth(1280 - LEFT_FREE);
    resizeWindow(1900);
    expectWidth(MOST);

    // The same for a width kept by an earlier visit: right from the first drawing.
    view.unmount();
    await openAt(1280);
    expectWidth(1280 - LEFT_FREE);
    resizeWindow(1900);
    expectWidth(MOST);
  });

  it("keeps her least width in a window too narrow for both", async () => {
    await openAt(1900);
    dragEdgeTo(10);
    resizeWindow(700);
    expectWidth(LEAST);
  });
});
