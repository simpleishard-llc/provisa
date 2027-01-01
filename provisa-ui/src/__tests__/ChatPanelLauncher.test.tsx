// Copyright (c) 2026 Kenneth Stott
// Canary: 5669671b-87c0-45d6-a94d-e882047af28f
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277: Polly's launcher is dragged to where it covers nothing, and stays there.

import { beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen } from "../test-utils/render";
import { ChatPanel } from "../components/ChatPanel";

vi.mock("../context/AuthContext", () => ({
  useAuth: () => ({
    capabilities: ["chat", "query_development"],
    role: { id: "analyst" },
    selectedRoles: [{ id: "analyst" }],
  }),
}));

const fetchMcpChatStatus = vi.fn();
vi.mock("../api/mcpChat", () => ({
  fetchMcpChatStatus: () => fetchMcpChatStatus(),
}));

describe("ChatPanel — the launcher is moved out of the way (REQ-2277)", () => {
  const at = () => {
    const { right, bottom } = screen.getByTestId("polly-launcher").style;
    return { right, bottom };
  };
  /** Presses her, moves by (x, y) and lets go, as a browser does: the click comes last. */
  const drag = (x: number, y: number) => {
    const button = screen.getByTestId("chat-panel-toggle");
    fireEvent.pointerDown(button, { button: 0, clientX: 900, clientY: 700 });
    fireEvent.pointerMove(window, { clientX: 900 + x, clientY: 700 + y });
    fireEvent.pointerUp(window, { clientX: 900 + x, clientY: 700 + y });
    fireEvent.click(button);
  };

  beforeEach(() => {
    localStorage.clear();
    fetchMcpChatStatus.mockReset();
  });

  it("stays where she is dropped, in this browser, and does not open", () => {
    const first = render(<ChatPanel />);
    expect(at()).toEqual({ right: "16px", bottom: "16px" });
    drag(-300, -200);
    expect(at()).toEqual({ right: "316px", bottom: "216px" });
    expect(fetchMcpChatStatus).not.toHaveBeenCalled();
    first.unmount();
    render(<ChatPanel />);
    expect(at()).toEqual({ right: "316px", bottom: "216px" });
  });

  it("stays inside the window, however far she is dragged", () => {
    render(<ChatPanel />);
    drag(-9000, -9000);
    expect(at()).toEqual({
      right: `${window.innerWidth - 44 - 8}px`,
      bottom: `${window.innerHeight - 44 - 8}px`,
    });
    drag(9000, 9000);
    expect(at()).toEqual({ right: "8px", bottom: "8px" });
  });

  it("opens on a press that hardly moved", async () => {
    fetchMcpChatStatus.mockResolvedValue({ configured: true, reason: "" });
    render(<ChatPanel />);
    drag(2, 1);
    expect(await screen.findByTestId("chat-panel")).toBeInTheDocument();
  });
});
