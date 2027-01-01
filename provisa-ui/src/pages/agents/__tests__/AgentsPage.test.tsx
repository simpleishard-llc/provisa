// Copyright (c) 2026 Kenneth Stott
// Canary: 8b75efa5-7584-4ba2-9427-6cea7ec09f05
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2465: the Agents page lists the agents a person may use, Ask your data first; the way to
// an agent's form is shown only to whoever may define it.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, within } from "../../../test-utils/render";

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

const offer = (name: string, chatPage: boolean, shipped = false) => ({
  name,
  domainId: "sales",
  purpose: `What ${name} is for`,
  domains: ["sales"],
  commands: [],
  openingMessage: null,
  suggestedQuestions: [],
  chatPage,
  uri: "",
  mcpAddress: `https://acme/mcp/agents/${name}` as string | null,
  shipped,
});
const DEFINED = [{ name: "ask_your_data", shipped: true }, { name: "sales_desk" }];
let offered: ReturnType<typeof offer>[];
let asked: string[];

beforeEach(() => {
  offered = [
    offer("ask_your_data", true, true),
    offer("sales_desk", true),
    offer("night_run", false),
  ];
  asked = [];
  vi.spyOn(globalThis, "fetch").mockImplementation(async (url) => {
    asked.push(String(url));
    const body = { agents: String(url).endsWith("/agent-definitions") ? DEFINED : offered };
    return new Response(JSON.stringify(body), { status: 200 });
  });
});
afterEach(() => vi.restoreAllMocks());

const open = () => render(<AgentsPage />, { initialEntries: ["/agents"] });

describe("the Agents page", () => {
  it("lists Ask your data first, then each agent with its purpose, chat and address", async () => {
    auth.capabilities = ["chat"];
    open();
    const list = await screen.findByTestId("agents-list");
    expect([...list.children].map((c) => c.getAttribute("data-testid"))).toEqual([
      "agent-ask_your_data",
      "agent-sales_desk",
      "agent-night_run",
    ]);
    // Named in the reader's language, and under Provisa's own domain, which says nothing here.
    const shipped = screen.getByTestId("agent-ask_your_data");
    expect(shipped).toHaveTextContent("Ask your data");
    expect(shipped).toHaveTextContent("Questions are answered from the tables");
    expect(screen.getByTestId("agent-ask_your_data-open")).toHaveAttribute(
      "href",
      "/agents/ask_your_data",
    );
    expect(screen.queryByTestId("agent-ask_your_data-copy")).toBeNull();
    const card = screen.getByTestId("agent-sales_desk");
    expect(card).toHaveTextContent("What sales_desk is for");
    expect(card).toHaveTextContent("https://acme/mcp/agents/sales_desk");
    expect(screen.getByTestId("agent-sales_desk-open")).toHaveAttribute(
      "href",
      "/agents/sales_desk",
    );
  });

  it("copies an agent's address, and shows none where the MCP server is off", async () => {
    auth.capabilities = ["chat"];
    const writeText = vi.fn(async () => {});
    vi.stubGlobal("navigator", { ...navigator, clipboard: { writeText } });
    offered[2].mcpAddress = null;
    open();
    const card = await screen.findByTestId("agent-sales_desk");
    fireEvent.click(within(card).getByRole("button", { name: "Copy the MCP address" }));
    expect(writeText).toHaveBeenCalledWith("https://acme/mcp/agents/sales_desk");
    vi.unstubAllGlobals();
    expect(within(screen.getByTestId("agent-night_run")).queryByTestId("agent-address")).toBeNull();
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
    expect(screen.queryByTestId("agent-ask_your_data-open")).toBeNull();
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
    // The one Provisa ships is copied, never edited.
    expect(screen.queryByTestId("agent-ask_your_data-edit")).toBeNull();
    expect(screen.getByTestId("agent-ask_your_data-copy")).toHaveAttribute("href", "/commands");
    expect(screen.queryByTestId("agent-sales_desk-copy")).toBeNull();
  });

  it("filters, and says so when nothing is left", async () => {
    auth.capabilities = ["chat"];
    open();
    await screen.findByTestId("agent-sales_desk");
    const filter = screen.getByRole("searchbox");
    fireEvent.change(filter, { target: { value: "night" } });
    expect(screen.queryByTestId("agent-sales_desk")).toBeNull();
    expect(screen.getByTestId("agent-night_run")).toBeInTheDocument();
    fireEvent.change(filter, { target: { value: "ask your" } });
    expect(screen.getByTestId("agent-ask_your_data")).toBeInTheDocument();
    expect(screen.queryByTestId("agent-night_run")).toBeNull();
    fireEvent.change(filter, { target: { value: "zzz" } });
    fireEvent.click(screen.getByTestId("agents-none-action"));
    expect(screen.getByTestId("agent-sales_desk")).toBeInTheDocument();
  });
});
