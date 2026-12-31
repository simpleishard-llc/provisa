// Copyright (c) 2026 Kenneth Stott
// Canary: b80a5c1f-63d7-4f2e-a914-07ce8d25f6b3
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2466: a command's result in the command's own template, in Provisa's chat: the reply holds
// the page in a frame that may run scripts and nothing more; the chat answers the page's handshake,
// gives it the rows and follows its height; and a confirmed command's template is shown without
// going back to the model. What the page can reach is e2e/command-template.spec.ts.

import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { act, fireEvent, render, screen, waitFor } from "../test-utils/render";
import { ChatPanel } from "../components/ChatPanel";
import { executeClientTool, type ClientToolContext } from "../mcp/clientTools";
import { RefusedChanges } from "../mcp/refusedChanges";

vi.mock("../context/AuthContext", () => ({
  useAuth: () => ({
    role: { id: "analyst" },
    selectedRoles: [{ id: "analyst" }],
    capabilities: [],
  }),
}));
vi.mock("../api/mcpChat", () => ({
  fetchMcpChatStatus: async () => ({ configured: true, reason: "" }),
}));

const ROWS = [{ initiative: "Billing", group: "Ops", severity: 3 }];
const ARTIFACT = { kind: "template", name: "change_map.html", html: "<p>map</p>", rows: ROWS };

beforeEach(() => sessionStorage.clear());
afterEach(() => vi.restoreAllMocks());

async function shown(): Promise<HTMLIFrameElement> {
  const events = [
    { type: "artifact", ...ARTIFACT },
    { type: "text", text: "Here is the map." },
    { type: "done" },
  ];
  vi.spyOn(globalThis, "fetch").mockResolvedValue(
    new Response(events.map((e) => `data: ${JSON.stringify(e)}\n\n`).join(""), { status: 200 }),
  );
  render(<ChatPanel />);
  fireEvent.click(screen.getByTestId("chat-panel-toggle"));
  await waitFor(() => screen.getByTestId("chat-panel"));
  fireEvent.change(screen.getByPlaceholderText(/Ask me a question/), {
    target: { value: "Show the change map" },
  });
  fireEvent.click(screen.getByTestId("chat-panel-send"));
  return (await screen.findByTestId("chat-command-result")) as HTMLIFrameElement;
}

function says(source: Window | null, data: object) {
  act(() => {
    window.dispatchEvent(new MessageEvent("message", { source, data }));
  });
}

describe("a command's result in its template (REQ-2466)", () => {
  it("is drawn in a frame that may only run scripts", async () => {
    const frame = await shown();
    expect(frame.getAttribute("sandbox")).toBe("allow-scripts");
    expect(frame.getAttribute("srcdoc")).toBe(ARTIFACT.html);
    expect(frame.title).toBe("Command result: change_map.html");
  });

  it("is given the rows, and answered nothing else", async () => {
    const frame = await shown();
    const page = frame.contentWindow!;
    const post = vi.spyOn(page, "postMessage").mockImplementation(() => undefined);
    says(page, { jsonrpc: "2.0", id: 1, method: "ui/initialize", params: {} });
    expect(post.mock.lastCall![0]).toMatchObject({
      id: 1,
      result: { protocolVersion: "2026-01-26", hostCapabilities: {} },
    });
    says(page, { jsonrpc: "2.0", method: "ui/notifications/initialized", params: {} });
    expect(post.mock.lastCall![0]).toMatchObject({
      method: "ui/notifications/tool-result",
      params: { structuredContent: { rows: ROWS } },
    });
    says(page, { jsonrpc: "2.0", id: 2, method: "tools/call", params: { name: "run_sql" } });
    says(window, { jsonrpc: "2.0", id: 3, method: "ui/initialize", params: {} });
    expect(post).toHaveBeenCalledTimes(2);
    says(page, {
      jsonrpc: "2.0",
      method: "ui/notifications/size-changed",
      params: { height: 320 },
    });
    expect(frame.style.height).toBe("320px");
    says(page, {
      jsonrpc: "2.0",
      method: "ui/notifications/size-changed",
      params: { height: 9e4 },
    });
    expect(frame.style.height).toBe("600px");
  });
});

describe("a confirmed command's result (REQ-2466)", () => {
  const ctx = {
    confirm: async () => true,
    changed: () => undefined,
    refusals: new RefusedChanges(),
    refusedBefore: String,
  } as unknown as ClientToolContext;
  const call = (answer: object) => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(new Response(JSON.stringify(answer)));
    return executeClientTool(
      "admin_request",
      { method: "POST", path: "/admin/mcp/call-command", body: { name: "change_map" } },
      ctx,
    );
  };

  it("hands its template to the chat, and the model its rows alone", async () => {
    const result = await call({ rows: ROWS, artifact: ARTIFACT });
    expect(result.success).toBe(true);
    expect(result.artifact).toEqual(ARTIFACT);
    expect(result.message).toContain("Billing");
    expect(result.message).not.toContain("<p>map</p>");
  });

  it("is as the server wrote it when the command has no template", async () => {
    const result = await call({ rows: ROWS });
    expect(result.artifact).toBeUndefined();
    expect(result.message).toContain(JSON.stringify({ rows: ROWS }));
  });
});
