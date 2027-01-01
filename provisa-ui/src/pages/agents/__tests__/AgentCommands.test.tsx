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
import type { AgentDefinition, AgentStep } from "../../../api/agents";
import { navDomains } from "../../../test-utils/navDomains";
import { fireEvent, render, screen, waitFor, within } from "../../../test-utils/render";
import { EMPTY_AGENT, asSaved } from "../agentDraft";

vi.mock("../../../hooks/useDefaultReadRoles", () => ({
  useDefaultReadRoles: () => [],
  forgetDefaultReadRoles: () => undefined,
}));
const auth = vi.hoisted(() => ({ capabilities: [] as string[] }));
vi.mock("../../../context/DomainFilterContext", async () => ({
  useDomainFilter: (await import("../../../test-utils/navDomains")).useNavDomainFilter,
}));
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
  fetchOrgRoles: vi.fn(async () => roles.list),
}));
const roles = vi.hoisted(() => ({
  list: [] as { id: string; parents?: string[] }[],
}));
const api = vi.hoisted(() => ({
  fetchAgentDefinitions: vi.fn(),
  fetchAgentDefinition: vi.fn(),
  saveAgentDefinition: vi.fn(),
  previewAgentPage: vi.fn(),
  fetchAgentWidgets: vi.fn(),
  fetchModelProviders: vi.fn(),
  fetchProviderModels: vi.fn(),
}));
vi.mock("../../../api/agents", async (original) => ({
  ...(await original<typeof import("../../../api/agents")>()),
  ...api,
}));

import { CommandsPage } from "../../CommandsPage";

/** What a save of the desk sends: its definition, without the address the server answers it with. */
const DESK_SENT: AgentDefinition = {
  ...EMPTY_AGENT,
  name: "sales_desk",
  domainId: "sales",
  roles: ["seller"],
  purpose: "Answers questions about sales",
};
const DESK: AgentDefinition = {
  ...DESK_SENT,
  mcpAddress: "https://acme/mcp/agents/sales_desk",
};
const HEADLESS: AgentDefinition = { ...DESK, name: "night_run", chatPage: false, mcpAddress: null };
const SHIPPED: AgentDefinition = {
  ...EMPTY_AGENT,
  name: "ask_your_data",
  domainId: "meta",
  roles: ["seller", "steward"],
  purpose: "Answer a question about the data",
  instructions: "You answer questions from data.",
  shipped: true,
};
const PLAIN = [
  { widget: "question_box", width: "whole", parameters: { placeholder: "" } },
  { widget: "text", width: "whole", parameters: { result: "answer" } },
];
/** A plan no model decides: a query of the asked region, a command given its figure, a text. */
const FIXED: AgentStep[] = [
  {
    name: "sales",
    does: "query",
    sql: "SELECT region, total FROM sales WHERE region = $1",
    params: [{ ask: "region" }],
    limit: { setting: "depth" },
    gives: null,
  },
  {
    name: "churn",
    does: "command",
    command: "of_churn",
    arguments: { above: { step: "sales", column: "total" }, unit: "%" },
    gives: "drivers",
  },
  {
    name: "summary",
    does: "text",
    text: "${region} sold {{sales[region=${region}].total}}.",
    gives: "summary",
  },
];
let stored: AgentDefinition[];

beforeEach(() => {
  auth.capabilities = ["agent_rw", "chat"];
  navDomains.reset();
  stored = [DESK, HEADLESS];
  roles.list = [{ id: "seller" }, { id: "steward" }];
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
  api.fetchModelProviders.mockResolvedValue(["gateway", "openai"]);
  api.fetchProviderModels.mockReset().mockResolvedValue(["gpt-x", "gpt-y"]);
  api.fetchAgentWidgets.mockResolvedValue([
    {
      name: "heading",
      group: "page",
      shows: "a heading",
      drawn_from: [],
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
    { name: "domains", group: "ask", shows: "the domains", parameters: [], drawn_from: [] },
    {
      name: "text",
      group: "answer",
      shows: "a text",
      drawn_from: [],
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
    { name: "question_box", group: "ask", shows: "the question", parameters: [], drawn_from: [] },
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

  it("lists the shipped agent whatever domains are checked, to read and copy alone", async () => {
    stored = [SHIPPED, DESK];
    navDomains.set(["sales", "returns"], ["sales"]);
    open("/commands");
    const row = await screen.findByTestId("commands-agent-row-ask_your_data");
    expect(screen.getByTestId("commands-agent-row-sales_desk")).toBeInTheDocument();
    fireEvent.click(row);
    expect(await screen.findByTestId("agent-shipped")).toHaveTextContent(
      "Provisa ships this agent as an example",
    );
    expect(screen.queryByTestId("agent-edit")).not.toBeInTheDocument();
    expect(screen.queryByTestId("command-delete-agent-ask_your_data")).not.toBeInTheDocument();
    fireEvent.click(screen.getByTestId("agent-section-instructions"));
    expect(screen.getByTestId("agent-read")).toHaveTextContent("You answer questions from data.");
    fireEvent.click(screen.getByTestId("command-duplicate-agent"));
    expect(await screen.findByTestId("agent-name")).toHaveValue("ask_your_data_copy");
    expect(screen.getByTestId("agent-domain")).toHaveValue("");
  });

  it("hides an agent of a domain that is not checked", async () => {
    stored = [SHIPPED, DESK];
    navDomains.set(["sales", "returns"], ["returns"]);
    open("/commands");
    await screen.findByTestId("commands-agent-row-ask_your_data");
    expect(screen.queryByTestId("commands-agent-row-sales_desk")).not.toBeInTheDocument();
  });

  /** Picks the domain and the role on the form's first tab. */
  const pickDomainAndRole = async () => {
    // Other domains lists the same names, so each option is picked in its own field's list.
    const pick = async (field: HTMLElement, name: string) => {
      fireEvent.click(field);
      await waitFor(() => expect(field).toHaveAttribute("aria-controls"));
      const list = document.getElementById(field.getAttribute("aria-controls")!)!;
      fireEvent.click(await within(list).findByRole("option", { name, hidden: true }));
    };
    await pick(screen.getByTestId("agent-domain"), "sales");
    const roles = screen.getByRole("combobox", { name: /Roles/ });
    expect(roles).not.toHaveAttribute("placeholder", "all"); // empty lets no one use it
    await pick(roles, "seller");
  };

  it("creates one from its name, domain and roles alone, then opens it to be read", async () => {
    stored = [];
    open("/commands", { newAgent: true });
    fireEvent.change(await screen.findByTestId("agent-name"), { target: { value: "sales_desk" } });
    await pickDomainAndRole();
    save();
    await waitFor(() =>
      expect(api.saveAgentDefinition).toHaveBeenCalledWith({
        ...EMPTY_AGENT,
        name: "sales_desk",
        domainId: "sales",
        roles: ["seller"],
      }),
    );
    expect(await screen.findByTestId("agent-read")).toBeInTheDocument();
  });

  it("creates one with every part of it filled in, in one save", async () => {
    stored = [];
    open("/commands", { newAgent: true });
    fireEvent.click(await screen.findByTestId("agent-section-instructions"));
    fireEvent.change(screen.getByTestId("agent-instructions"), {
      target: { value: "Use net sales." },
    });
    fireEvent.click(screen.getByTestId("agent-section-command"));
    fireEvent.change(screen.getByTestId("agent-name"), { target: { value: "sales_desk" } });
    fireEvent.change(screen.getByTestId("agent-purpose"), { target: { value: "Sales" } });
    await pickDomainAndRole();
    expect(api.saveAgentDefinition).not.toHaveBeenCalled();
    save();
    await waitFor(() => expect(api.saveAgentDefinition).toHaveBeenCalledTimes(1));
    expect(api.saveAgentDefinition).toHaveBeenCalledWith({
      ...EMPTY_AGENT,
      name: "sales_desk",
      domainId: "sales",
      roles: ["seller"],
      purpose: "Sales",
      instructions: "Use net sales.",
    });
  });

  it("saves nothing without a name, domain and role, and shows what is missing", async () => {
    open("/commands", { newAgent: true });
    fireEvent.click(await screen.findByTestId("agent-section-instructions"));
    expect(screen.queryByTestId("agent-name")).toBeNull();
    save();
    const name = await screen.findByTestId("agent-name");
    await waitFor(() => expect(name).toHaveFocus());
    for (const field of [
      name,
      screen.getByTestId("agent-domain"),
      screen.getByRole("combobox", { name: /Roles/ }),
    ])
      expect(field).toHaveAttribute("aria-invalid", "true");
    expect(api.saveAgentDefinition).not.toHaveBeenCalled();
  });

  it("does not save an agent whose last role was taken away", async () => {
    stored = [{ ...DESK, roles: [] }];
    open("/commands?command=agent%3Asales_desk", { editAgent: "sales_desk" });
    fireEvent.click(await screen.findByTestId("agent-section-instructions"));
    save();
    expect(await screen.findByRole("combobox", { name: /Roles/ })).toHaveAttribute(
      "aria-invalid",
      "true",
    );
    expect(api.saveAgentDefinition).not.toHaveBeenCalled();
  });

  it("asks for no page of a new agent until it has its name, domain and roles", async () => {
    open("/commands", { newAgent: true });
    fireEvent.click(await screen.findByTestId("agent-section-page"));
    expect(await screen.findByTestId("agent-live-waiting")).toHaveTextContent(
      "Give the agent a name, a domain and at least one role",
    );
    expect(screen.getByTestId("agent-start-layout")).toBeDisabled();
    fireEvent.click(screen.getByTestId("agent-section-command"));
    fireEvent.change(screen.getByTestId("agent-name"), { target: { value: "new_desk" } });
    await pickDomainAndRole();
    expect(api.previewAgentPage).not.toHaveBeenCalled();
    fireEvent.click(screen.getByTestId("agent-section-page"));
    const live = await screen.findByTestId("agent-live-view");
    expect(await within(live).findByTestId("agent-result-answer")).toBeInTheDocument();
    expect(screen.queryByTestId("agent-live-waiting")).toBeNull();
  });

  it("leaves nothing behind when a new agent is cancelled", async () => {
    open("/commands", { newAgent: true });
    fireEvent.change(await screen.findByTestId("agent-name"), { target: { value: "new_desk" } });
    fireEvent.click(screen.getByRole("button", { name: /Cancel/ }));
    await waitFor(() => expect(screen.queryByTestId("agent-form")).toBeNull());
    expect(api.saveAgentDefinition).not.toHaveBeenCalled();
  });

  it.each([
    ["command", /The domain the agent belongs to/, "name-domain-and-roles"],
    [
      "command",
      /Functions, webhooks and other agents this agent may call/,
      "other-domains-and-commands",
    ],
    ["steps", /One thing the agent does to answer/, "steps"],
    ["instructions", /Instructions for one kind of task/, "instructions-and-skills"],
    ["contract", /The named answers the agent returns/, "results"],
    ["contract", /Values that change how the agent works/, "settings"],
    ["page", /Results shows what the agent keeps up to date/, "page-layout"],
  ])("explains a field of the tab %s behind a (?), with its docs: %s", async (tab, help, docs) => {
    open("/commands", { newAgent: true });
    fireEvent.click(await screen.findByTestId(`agent-section-${tab}`));
    fireEvent.click(screen.getByRole("img", { name: help }));
    expect(await screen.findByTestId("field-help-docs")).toHaveAttribute(
      "href",
      `/docs?page=define-an-agent/#${docs}`,
    );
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
    await pickDomainAndRole();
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
    await pickDomainAndRole();
    fireEvent.submit(screen.getByTestId("agent-form"));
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
      target: { value: "month-end" },
    });
    fireEvent.change(skill.getByRole("textbox", { name: "SKILL.md" }), {
      target: { value: "Close the month." },
    });
    save();
    await waitFor(() =>
      expect(api.saveAgentDefinition).toHaveBeenCalledWith({
        ...DESK_SENT,
        instructions: "Use net sales.",
        skills: [{ name: "month-end", files: { "SKILL.md": "Close the month." } }],
      }),
    );
  });

  it("says beside the roles being edited who may use it, with no warning of React's", async () => {
    const warned = vi.spyOn(console, "error").mockImplementation(() => undefined);
    open("/commands?command=agent%3Asales_desk", { editAgent: "sales_desk" });
    expect(await screen.findByText(/An agent gives no one more data than/)).toBeInTheDocument();
    expect(warned.mock.calls.filter(([m]) => String(m).includes("React.Fragment"))).toEqual([]);
    warned.mockRestore();
  });

  it("shows the one step of an agent that reasons: the model, what it is given and returns", async () => {
    stored = [
      {
        ...SHIPPED,
        contract: {
          ask: [{ name: "region", type: "text", default: null, options: [], required: true }],
          results: [{ name: "answer", type: "text", description: "" }],
        },
      } as AgentDefinition,
    ];
    open("/commands?command=agent%3Aask_your_data");
    fireEvent.click(await screen.findByTestId("agent-section-steps"));
    const step = screen.getByTestId("agent-step-0");
    expect(step).toHaveTextContent("Step 1: answer");
    expect(step).toHaveTextContent("Step typeInfer a result");
    expect(step).toHaveTextContent("ModelThe organization's model");
    expect(step).toHaveTextContent("InputsYour questionregion, asked with the question");
    expect(step).toHaveTextContent("Resultanswer");
    expect(screen.queryByTestId("agent-step-1")).toBeNull();
  });

  it("shows the steps of a fixed plan in order, each with its inputs and its result", async () => {
    stored = [{ ...DESK, plan: FIXED }];
    open("/commands?command=agent%3Asales_desk");
    fireEvent.click(await screen.findByTestId("agent-section-steps"));
    const [query, command, text] = [0, 1, 2].map((i) => screen.getByTestId(`agent-step-${i}`));
    expect(query).toHaveTextContent("Step typeRun a query");
    expect(query).toHaveTextContent("SELECT region, total FROM sales WHERE region = $1");
    expect(query).toHaveTextContent("$1: region, asked with the question");
    expect(query).toHaveTextContent("Rows at most: The setting depth");
    expect(query).toHaveTextContent("ResultRows for the steps after it");
    expect(command).toHaveTextContent("Commandof_churn");
    expect(command).toHaveTextContent("above: total from step sales, row 1");
    expect(command).toHaveTextContent('unit: "%"');
    expect(command).toHaveTextContent("Resultdrivers");
    expect(text).toHaveTextContent("region, asked with the questionFigures from sales");
    expect(text).toHaveTextContent("Resultsummary");
  });

  it("keeps the steps of an agent when something else in it is changed", async () => {
    stored = [{ ...DESK, plan: FIXED }];
    open("/commands?command=agent%3Asales_desk", { editAgent: "sales_desk" });
    fireEvent.click(await screen.findByTestId("agent-section-instructions"));
    fireEvent.change(screen.getByTestId("agent-instructions"), {
      target: { value: "Use net sales." },
    });
    save();
    await waitFor(() =>
      expect(api.saveAgentDefinition).toHaveBeenCalledWith({
        ...DESK_SENT,
        plan: FIXED,
        instructions: "Use net sales.",
      }),
    );
  });

  it("names the provider and model of a model step, and goes back to the organization's", async () => {
    open("/commands?command=agent%3Asales_desk", { editAgent: "sales_desk" });
    fireEvent.click(await screen.findByTestId("agent-section-steps"));
    expect(screen.queryByTestId("agent-step-0-model")).toBeNull();
    fireEvent.click(screen.getByTestId("agent-step-0-provider"));
    fireEvent.click(await screen.findByRole("option", { name: "openai", hidden: true }));
    expect(api.fetchProviderModels).toHaveBeenCalledWith("openai");
    fireEvent.change(await screen.findByTestId("agent-step-0-model"), {
      target: { value: "gpt-y " },
    });
    save();
    const plan = [{ name: "answer", does: "model", provider: "openai", model: "gpt-y" }];
    await waitFor(() =>
      expect(api.saveAgentDefinition).toHaveBeenCalledWith({ ...DESK_SENT, plan }),
    );
    fireEvent.click(await screen.findByTestId("agent-section-steps"));
    expect(await screen.findByText("openai · gpt-y")).toBeInTheDocument();
  });

  it("says why a provider lists no models, and still takes a model's name", async () => {
    api.fetchProviderModels.mockRejectedValue(new Error("enter the model name directly"));
    stored = [{ ...DESK, plan: [{ name: "answer", does: "model", provider: "old", model: "m" }] }];
    open("/commands?command=agent%3Asales_desk", { editAgent: "sales_desk" });
    fireEvent.click(await screen.findByTestId("agent-section-steps"));
    expect(await screen.findByText("enter the model name directly")).toBeInTheDocument();
    // A provider no longer set up is still shown as the one it names.
    expect(screen.getByTestId("agent-step-0-provider")).toHaveValue("old");
    expect(screen.getByTestId("agent-step-0-model")).toHaveValue("m");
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

describe("the MCP address in the form", () => {
  it("is shown with a copy button, and is no part of what is saved", async () => {
    open("/commands?command=agent%3Asales_desk", { editAgent: "sales_desk" });
    const form = await screen.findByTestId("agent-form");
    const address = within(form).getByTestId("agent-address");
    expect(address).toHaveTextContent("https://acme/mcp/agents/sales_desk");
    expect(
      within(address).getByRole("button", { name: "Copy the MCP address" }),
    ).toBeInTheDocument();
    fireEvent.click(screen.getByTestId("agent-save"));
    await waitFor(() => expect(api.saveAgentDefinition).toHaveBeenCalled());
    expect(api.saveAgentDefinition.mock.calls[0][0]).not.toHaveProperty("mcpAddress");
  });

  it("is not shown where the MCP server is off", async () => {
    open("/commands?command=agent%3Anight_run", { editAgent: "night_run" });
    const form = await screen.findByTestId("agent-form");
    expect(within(form).queryByTestId("agent-address")).toBeNull();
  });
});

describe("who may use it", () => {
  it("reads as the topmost roles, each opening to the roles that inherit from it", async () => {
    roles.list = [{ id: "seller" }, { id: "steward", parents: ["seller"] }];
    stored = [{ ...DESK, roles: ["seller", "steward"] }];
    open("/commands?command=agent%3Asales_desk");
    const shown = await screen.findByTestId("agent-roles");
    expect(within(shown).getByTestId("agent-roles-chip-seller")).toBeInTheDocument();
    expect(within(shown).queryByText("steward")).toBeNull();
    fireEvent.click(within(shown).getByTestId("agent-roles-more-seller"));
    expect(within(shown).getByTestId("agent-roles-inherited-seller-steward")).toBeInTheDocument();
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
