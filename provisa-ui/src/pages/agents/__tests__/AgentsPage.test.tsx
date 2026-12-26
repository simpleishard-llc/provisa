// Copyright (c) 2026 Kenneth Stott
// Canary: 8b75efa5-7584-4ba2-9427-6cea7ec09f05
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2465: the Agents page lists the agents a person may use, the general chat first; the way to
// an agent's form is shown only to whoever may define it.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen } from "../../../test-utils/render";

const auth = vi.hoisted(() => ({ capabilities: [] as string[] }));
vi.mock("../../../context/AuthContext", async (original) => ({
  ...(await original<typeof import("../../../context/AuthContext")>()),
  useAuth: () => ({
    ...auth,
    loading: false,
    demonstrated: [],
    role: { id: "seller" },
    actingRoles: "seller",
  }),
}));

import { AgentsPage } from "../../AgentsPage";

const offer = (name: string, chatPage: boolean) => ({
  name,
  domainId: "sales",
  purpose: `What ${name} is for`,
  domains: ["sales"],
  commands: [],
  openingMessage: null,
  suggestedQuestions: [],
  chatPage,
  uri: "",
});
let offered: ReturnType<typeof offer>[];
let asked: string[];

beforeEach(() => {
  offered = [offer("sales_desk", true), offer("night_run", false)];
  asked = [];
  vi.spyOn(globalThis, "fetch").mockImplementation(async (url) => {
    asked.push(String(url));
    const body = String(url).endsWith("/admin/mcp-server")
      ? { enabled: true, url: "https://acme/mcp" }
      : { agents: String(url).endsWith("/agent-definitions") ? [{ name: "sales_desk" }] : offered };
    return new Response(JSON.stringify(body), { status: 200 });
  });
});
afterEach(() => vi.restoreAllMocks());

const open = () => render(<AgentsPage />, { initialEntries: ["/agents"] });

describe("the Agents page", () => {
  it("lists the general chat first, then each agent with its purpose, chat and address", async () => {
    auth.capabilities = ["chat"];
    open();
    const list = await screen.findByTestId("agents-list");
    expect([...list.children].map((c) => c.getAttribute("data-testid"))).toEqual([
      "agent-general",
      "agent-sales_desk",
      "agent-night_run",
    ]);
    expect(screen.getByTestId("agent-general-open")).toHaveAttribute("href", "/explore");
    const card = screen.getByTestId("agent-sales_desk");
    expect(card).toHaveTextContent("What sales_desk is for");
    expect(card).toHaveTextContent("https://acme/mcp/agents/sales_desk");
    expect(screen.getByTestId("agent-sales_desk-open")).toHaveAttribute(
      "href",
      "/agents/sales_desk",
    );
  });

  it("offers no chat of an agent without a chat page, and none without the chat right", async () => {
    auth.capabilities = ["chat"];
    const first = open();
    await screen.findByTestId("agent-night_run");
    expect(screen.queryByTestId("agent-night_run-open")).toBeNull();
    first.unmount();
    auth.capabilities = [];
    open();
    expect(await screen.findByTestId("agent-sales_desk")).toHaveTextContent("https://acme/mcp");
    expect(screen.queryByTestId("agent-sales_desk-open")).toBeNull();
    expect(screen.queryByTestId("agent-general")).toBeNull();
  });

  it("shows Edit and the new agent's button only to whoever may define agents", async () => {
    auth.capabilities = ["chat"];
    const first = open();
    await screen.findByTestId("agent-sales_desk");
    expect(screen.queryByTestId("agent-sales_desk-edit")).toBeNull();
    expect(screen.queryByTestId("agents-new")).toBeNull();
    expect(asked.some((url) => url.includes("agent-definitions"))).toBe(false);
    first.unmount();
    auth.capabilities = ["chat", "agent_rw"];
    open();
    expect(await screen.findByTestId("agent-sales_desk-edit")).toHaveAttribute(
      "href",
      "/commands?command=agent%3Asales_desk",
    );
    // One it may use and not define.
    expect(screen.queryByTestId("agent-night_run-edit")).toBeNull();
    expect(screen.getByTestId("agents-new")).toBeInTheDocument();
  });

  it("filters, and says so when nothing is left", async () => {
    auth.capabilities = ["chat"];
    open();
    await screen.findByTestId("agent-sales_desk");
    const filter = screen.getByRole("searchbox");
    fireEvent.change(filter, { target: { value: "night" } });
    expect(screen.queryByTestId("agent-sales_desk")).toBeNull();
    expect(screen.getByTestId("agent-night_run")).toBeInTheDocument();
    fireEvent.change(filter, { target: { value: "zzz" } });
    fireEvent.click(screen.getByTestId("agents-none-action"));
    expect(screen.getByTestId("agent-sales_desk")).toBeInTheDocument();
  });
});
