// Copyright (c) 2026 Kenneth Stott
// Canary: c25e94d4-1d22-4541-b510-bf71cac87c56
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2478: an agent is the third type of command: listed, filtered and defined on the Commands
// page. REQ-2465: one form defines it, and only its name, domain and roles are required; its
// layout is edited beside a live view of the page.

import { beforeEach, describe, expect, it, vi } from "vitest";
import type { AgentDefinition } from "../../../api/agents";
import { fireEvent, render, screen, waitFor, within } from "../../../test-utils/render";
import { EMPTY_AGENT, asSaved } from "../agentDraft";

vi.mock("../../../hooks/useDefaultReadRoles", () => ({
  useDefaultReadRoles: () => [],
  forgetDefaultReadRoles: () => undefined,
}));
const auth = vi.hoisted(() => ({ capabilities: [] as string[] }));
vi.mock("../../../context/AuthContext", async (original) => ({
  ...(await original<typeof import("../../../context/AuthContext")>()),
  useAuth: () => ({
    ...auth,
    loading: false,
    demonstrated: [],
    role: { id: "steward" },
    actingRoles: "steward",
    selectedRoles: [{ id: "steward" }],
    availableRoles: [{ id: "steward" }],
    selectedDerivedRoles: [],
    derivedRoles: [],
    domainAccess: ["*"],
    activeOrgId: "acme",
  }),
}));
const held = vi.hoisted(() => ({
  sources: { sources: [], loading: false, refetch: () => undefined },
  domains: { domains: [{ id: "sales" }, { id: "returns" }], loading: false },
}));
vi.mock("../../../hooks/useAdminQueries", async (original) => ({
  ...(await original<typeof import("../../../hooks/useAdminQueries")>()),
  useSources: () => held.sources,
  useDomains: () => held.domains,
}));
vi.mock("../../../api/actions", async (original) => ({
  ...(await original<typeof import("../../../api/actions")>()),
  fetchActions: vi.fn(async () => ({ functions: [], webhooks: [] })),
}));
vi.mock("../../../api/admin", async (original) => ({
  ...(await original<typeof import("../../../api/admin")>()),
  fetchOrgRoles: vi.fn(async () => [{ id: "seller" }, { id: "steward" }]),
  fetchMcpServer: vi.fn(async () => ({ enabled: true, url: "https://acme/mcp" })),
}));
const api = vi.hoisted(() => ({
  fetchAgentDefinitions: vi.fn(),
  fetchAgentDefinition: vi.fn(),
  saveAgentDefinition: vi.fn(),
  previewAgentPage: vi.fn(),
  fetchAgentWidgets: vi.fn(),
}));
vi.mock("../../../api/agents", async (original) => ({
  ...(await original<typeof import("../../../api/agents")>()),
  ...api,
}));

import { CommandsPage } from "../../CommandsPage";

const DESK: AgentDefinition = {
  ...EMPTY_AGENT,
  name: "sales_desk",
  domainId: "sales",
  roles: ["seller"],
  purpose: "Answers questions about sales",
};
const HEADLESS: AgentDefinition = { ...DESK, name: "night_run", chatPage: false };
const PLAIN = [
  { widget: "question_box", width: "whole", parameters: { placeholder: "" } },
  { widget: "text", width: "whole", parameters: { result: "answer" } },
];
let stored: AgentDefinition[];

beforeEach(() => {
  auth.capabilities = ["agent_rw", "chat"];
  stored = [DESK, HEADLESS];
  api.fetchAgentDefinitions.mockImplementation(async () => stored);
  api.saveAgentDefinition.mockReset().mockImplementation(async (a: AgentDefinition) => {
    stored = [...stored.filter((s) => s.name !== a.name), a];
    return a;
  });
  api.previewAgentPage.mockReset().mockImplementation(async (a: AgentDefinition) => ({
    page: {
      settings: [],
      page: a.layout.length ? "own" : "plain",
      views: ["chat"],
      layout: a.layout.length ? a.layout : PLAIN,
    },
    contract: { ask: [], results: [{ name: "answer", type: "text", description: "" }] },
  }));
  api.fetchAgentWidgets.mockResolvedValue([
    {
      name: "heading",
      group: "page",
      shows: "a heading",
      parameters: [
        {
          name: "text",
          type: "text",
          required: true,
          default: null,
          options: [],
          result_type: null,
        },
      ],
    },
    { name: "domains", group: "ask", shows: "the domains", parameters: [] },
    {
      name: "text",
      group: "answer",
      shows: "a text",
      parameters: [
        {
          name: "result",
          type: "result",
          required: true,
          default: null,
          options: [],
          result_type: "text",
        },
      ],
    },
    { name: "question_box", group: "ask", shows: "the question", parameters: [] },
  ]);
});

const open = (path = "/commands", state?: unknown) => {
  const at = new URL(path, "http://x");
  return render(<CommandsPage />, {
    initialEntries: [{ pathname: at.pathname, search: at.search, state }],
  });
};
const save = () => fireEvent.click(screen.getByTestId("agent-save"));

describe("agents on the Commands page", () => {
  it("lists every agent, one without a chat page among them, and filters by type", async () => {
    open();
    expect(await screen.findByTestId("commands-agent-row-sales_desk")).toHaveTextContent(
      "Has a chat page",
    );
    expect(screen.getByTestId("commands-agent-row-night_run")).toHaveTextContent("No chat page");
    expect(screen.getByTestId("commands-functions-list")).toBeInTheDocument();
    fireEvent.click(within(screen.getByTestId("commands-counts")).getByText(/^Agent/));
    await waitFor(() => expect(screen.queryByTestId("commands-functions-list")).toBeNull());
    expect(screen.getByTestId("commands-agent-row-sales_desk")).toBeInTheDocument();
  });

  it("shows no agent to a person who may not define one", async () => {
    auth.capabilities = ["table_registration"];
    api.fetchAgentDefinitions.mockClear();
    open();
    await screen.findByTestId("commands-functions-list");
    expect(screen.queryByTestId("commands-agents-list")).toBeNull();
    expect(api.fetchAgentDefinitions).not.toHaveBeenCalled();
  });

  it("creates one from its name, domain and roles, then opens it to be edited", async () => {
    stored = [];
    open("/commands", { newAgent: true });
    fireEvent.change(await screen.findByTestId("agent-name"), { target: { value: "sales_desk" } });
    fireEvent.click(screen.getByTestId("agent-domain"));
    fireEvent.click(await screen.findByRole("option", { name: "sales", hidden: true }));
    fireEvent.click(screen.getByRole("combobox", { name: /Roles/ }));
    fireEvent.click(await screen.findByRole("option", { name: "seller", hidden: true }));
    save();
    await waitFor(() =>
      expect(api.saveAgentDefinition).toHaveBeenCalledWith({
        ...EMPTY_AGENT,
        name: "sales_desk",
        domainId: "sales",
        roles: ["seller"],
      }),
    );
    expect(await screen.findByTestId("agent-form")).toBeInTheDocument();
  });

  it("starts one as a copy of another, which is given its own name, domain and roles", async () => {
    api.fetchAgentDefinition.mockResolvedValue({
      ...EMPTY_AGENT,
      name: "ask_your_data",
      domainId: "meta",
      roles: ["seller", "steward"],
      otherDomains: ["returns", "sales"],
      instructions: "You answer questions from data.",
      layout: PLAIN,
    });
    stored = [];
    open("/commands", { copyAgent: "ask_your_data" });
    const name = await screen.findByTestId("agent-name");
    expect(api.fetchAgentDefinition).toHaveBeenCalledWith("ask_your_data");
    expect(name).toHaveValue("");
    fireEvent.change(name, { target: { value: "my_questions" } });
    fireEvent.click(screen.getByTestId("agent-domain"));
    fireEvent.click(await screen.findByRole("option", { name: "sales", hidden: true }));
    fireEvent.click(screen.getByRole("combobox", { name: /Roles/ }));
    fireEvent.click(await screen.findByRole("option", { name: "seller", hidden: true }));
    save();
    await waitFor(() =>
      expect(api.saveAgentDefinition).toHaveBeenCalledWith({
        ...EMPTY_AGENT,
        name: "my_questions",
        domainId: "sales",
        roles: ["seller"],
        otherDomains: ["returns"],
        instructions: "You answer questions from data.",
        layout: PLAIN,
      }),
    );
  });

  it("does not save a new agent over one of the same name", async () => {
    open("/commands", { newAgent: true });
    fireEvent.change(await screen.findByTestId("agent-name"), { target: { value: "sales_desk" } });
    fireEvent.submit(document.getElementById("agent-create-form")!);
    expect(
      await screen.findByText("An agent named sales_desk already exists."),
    ).toBeInTheDocument();
    expect(api.saveAgentDefinition).not.toHaveBeenCalled();
  });

  it("says that an outside client decides how it uses the instructions, and saves them", async () => {
    open("/commands?command=agent%3Asales_desk", { editAgent: "sales_desk" });
    fireEvent.click(await screen.findByTestId("agent-section-instructions"));
    expect(
      screen.getByText("An outside MCP client decides for itself how it uses them."),
    ).toBeInTheDocument();
    fireEvent.change(screen.getByTestId("agent-instructions"), {
      target: { value: "Use net sales." },
    });
    fireEvent.click(screen.getByTestId("agent-add-skill"));
    const skill = within(screen.getByTestId("agent-skill-0"));
    fireEvent.change(skill.getByRole("textbox", { name: /Skill name/ }), {
      target: { value: "month_end" },
    });
    fireEvent.change(skill.getByRole("textbox", { name: "SKILL.md" }), {
      target: { value: "Close the month." },
    });
    save();
    await waitFor(() =>
      expect(api.saveAgentDefinition).toHaveBeenCalledWith({
        ...DESK,
        instructions: "Use net sales.",
        skills: [{ name: "month_end", files: { "SKILL.md": "Close the month." } }],
      }),
    );
  });

  it("lays the page out beside a live view, starting from the plain page", async () => {
    open("/commands?command=agent%3Asales_desk", { editAgent: "sales_desk" });
    fireEvent.click(await screen.findByTestId("agent-section-page"));
    const live = await screen.findByTestId("agent-live-view");
    expect(await within(live).findByTestId("agent-result-answer")).toHaveTextContent(
      "A sample result",
    );
    fireEvent.click(screen.getByTestId("agent-start-layout"));
    expect(screen.getByTestId("agent-layout-block-1")).toBeInTheDocument();
    fireEvent.click(screen.getByTestId("agent-add-block"));
    fireEvent.change(
      within(screen.getByTestId("agent-layout-block-2")).getByRole("textbox", { name: /^Text/ }),
      { target: { value: "Sales at a glance" } },
    );
    expect(await within(live).findByText("Sales at a glance")).toBeInTheDocument();
    fireEvent.click(screen.getAllByRole("button", { name: "Move Heading up" })[0]);
    save();
    await waitFor(() => expect(api.saveAgentDefinition).toHaveBeenCalled());
    const { layout } = api.saveAgentDefinition.mock.calls[0][0] as AgentDefinition;
    expect(layout.map((b) => b.widget)).toEqual(["question_box", "heading", "text"]);
  });

  it("keeps the last good view, with why, while the agent as typed is refused", async () => {
    open("/commands?command=agent%3Asales_desk", { editAgent: "sales_desk" });
    fireEvent.click(await screen.findByTestId("agent-section-page"));
    const live = await screen.findByTestId("agent-live-view");
    await within(live).findByTestId("agent-result-answer");
    api.previewAgentPage.mockRejectedValue(new Error("layout block 1 is no widget"));
    fireEvent.click(screen.getByTestId("agent-start-layout"));
    expect(await screen.findByTestId("agent-live-refused")).toHaveTextContent(
      "layout block 1 is no widget",
    );
    expect(within(live).getByTestId("agent-result-answer")).toBeInTheDocument();
  });

  it("says why the blocks are not shown when their widgets cannot be read", async () => {
    stored = [{ ...DESK, layout: PLAIN as AgentDefinition["layout"] }];
    api.fetchAgentWidgets.mockRejectedValue(new Error("Agent widgets failed (503)"));
    open("/commands?command=agent%3Asales_desk");
    fireEvent.click(await screen.findByTestId("agent-section-page"));
    const said = await screen.findByTestId("agent-widgets-error");
    expect(said).toHaveTextContent("Agent widgets failed (503)");
    // A read view draws its fields and nothing else (App.css, .form-read).
    expect(said).toHaveClass("form-field");
  });

  it("reads an agent with its chat and its MCP address, and copies it without its roles", async () => {
    open("/commands?command=agent%3Asales_desk");
    const read = await screen.findByTestId("agent-read");
    expect(within(read).getByTestId("agent-open-chat")).toHaveAttribute(
      "href",
      "/agents/sales_desk",
    );
    expect(read).toHaveTextContent("https://acme/mcp/agents/sales_desk");
    expect(read).toHaveTextContent("Answers questions about sales");
    fireEvent.click(screen.getByTestId("command-duplicate-agent"));
    expect(await screen.findByTestId("agent-name")).toHaveValue("sales_desk_copy");
  });
});

describe("what is saved", () => {
  it("leaves out empty lines and blank texts", () => {
    expect(
      asSaved({
        ...DESK,
        purpose: " ",
        suggestedQuestions: ["How did May go?", "", " "],
        contract: { ask: [], results: [] },
      }),
    ).toEqual({ ...DESK, purpose: null, suggestedQuestions: ["How did May go?"], contract: null });
  });
});
