// Copyright (c) 2026 Kenneth Stott
// Canary: f0b20524-c37f-4034-8cae-d5b51bf049d5
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2465, REQ-2427: Ask your data, the agent Provisa ships: the question box with the domains, the
// role and Strict at its foot, the example chips, the answer as a chart or a table with how it was
// reached beside it, and one tab per language with its own state. Every part of it is a widget of
// the layout, so what is drawn here is drawn for a copy of it too.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { useEffect } from "react";
import userEvent from "@testing-library/user-event";
import { Route, Routes, useLocation } from "react-router-dom";
import type { AgentBlock, AgentValue } from "../../../api/agents";
import type { MadeDetail } from "../../../hooks/useMcpChat";
import { getStored, removeStored } from "../../../lib/browserStorage";
import { act, render, screen, waitFor, within } from "../../../test-utils/render";
import { chartColumns, chartShape, opensAsChart, withCategory, withMeasure } from "../../nl/answer";
import { barsOf } from "../../nl/bars";

// The roles acted as, which a test may change.
const acting = vi.hoisted(() => ({ roles: "analyst,steward" }));
vi.mock("../../../context/AuthContext", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../context/AuthContext")>()),
  // "Role: All": the selected roles as one set, never the first of them alone (REQ-1620).
  useAuth: () => ({
    capabilities: ["chat", "query_development"],
    loading: false,
    role: { id: "analyst" },
    actingRoles: acting.roles,
    availableRoles: [{ id: "analyst" }],
    selectedRole: { id: "analyst" },
    selectedRoles: [{ id: "analyst" }, { id: "steward" }],
    derivedRoles: [],
    selectedDerivedRoles: [],
    roles: [],
    displayName: "Ada",
  }),
}));
// In-memory idb-keyval, where a conversation is kept.
const idb = vi.hoisted(() => new Map<string, unknown>());
vi.mock("idb-keyval", () => ({
  get: vi.fn(async (k: string) => idb.get(k)),
  set: vi.fn(async (k: string, v: unknown) => void idb.set(k, v)),
  del: vi.fn(async (k: string) => void idb.delete(k)),
  keys: vi.fn(async () => [...idb.keys()]),
}));
const fetchNlExamples = vi.hoisted(() => vi.fn());
vi.mock("../../../api/admin", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../api/admin")>()),
  fetchNlExamples,
}));

import i18n from "../../../i18n";
import { AgentPage } from "../../AgentPage";
import { ChatPanel } from "../../../components/ChatPanel";
import { resetPollyHintsForTest } from "../../../context/pollyHints";
import { conversationKey } from "../agentPage";
import { restoreOwnAnswer, showDemoAnswer } from "../../../tour/askDemo";
import { readBulk } from "../../../lib/bulkStorage";

const EXAMPLES = ["How many pets per species?", "Inquiries of each user", "List the pets"];
const NAME = "ask_your_data";
const LANGUAGES = ["cypher", "graphql", "sql", "grpc", "jsonapi", "openapi"];
const DOMAINS = ["sales", "support"];
const block = (
  widget: string,
  parameters: Record<string, unknown> = {},
  width: AgentBlock["width"] = "whole",
): AgentBlock => ({ widget, width, parameters });
// As provisa/agents/ask_your_data.py lays it out, each parameter given as the server gives it.
const LAYOUT = [
  block("guidance", { text: "", folded: true }),
  block("question_box", { placeholder: "" }),
  block("setting", { setting: "domains", in_box: true }),
  block("role", { in_box: true }),
  block("setting", { setting: "strict", in_box: true }),
  block("setting", { setting: "languages", in_box: true }),
  block("suggested_questions", { source: "model" }),
  block("answer_heading", { rows: true, time: true, route: true }),
  block("text", { result: "summary" }),
  block("chart", { result: "answer", table_switch: true }, "half"),
  block("explanation", { expanded: true }, "half"),
  block("queries", { languages: LANGUAGES, copy: true, open: true, expanded: true }),
  block("conversation", { place: "follow_up" }),
];

let kept: Record<string, AgentValue>;
let strictFixed: boolean;
let saved: Record<string, AgentValue>[];
let refusal: string | null;
let pages: number;

const page = () => {
  const setting = (name: string, type: string, byDefault: AgentValue, options: string[]) => ({
    name,
    type,
    options,
    default: byDefault,
    setter: "person",
    fixed: name === "strict" && strictFixed,
    value: name === "strict" && strictFixed ? true : (kept[name] ?? byDefault),
  });
  return {
    settings: [
      setting("domains", "domains", DOMAINS, DOMAINS),
      setting("strict", "boolean", true, []),
      setting("languages", "choices", LANGUAGES, LANGUAGES),
    ],
    page: "own",
    views: ["results", "chat"],
    layout: LAYOUT,
  };
};

interface Turn {
  headers: Record<string, string>;
  body: Record<string, unknown> & { messages: { role: string; content: unknown }[] };
  answer: (...events: Record<string, unknown>[]) => Promise<void>;
}
let turns: Turn[];

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });

function answered(url: string, init: RequestInit | undefined): Response | Promise<Response> {
  if (url.includes("/admin/mcp/chat/status")) return json({ configured: true, reason: "" });
  if (url.endsWith(`/admin/agents/${NAME}`))
    return json({
      name: NAME,
      domainId: "meta",
      purpose: "",
      domains: DOMAINS,
      commands: [],
      openingMessage: null,
      suggestedQuestions: [],
      chatPage: true,
      mcpAddress: null,
      uri: "",
      shipped: true,
    });
  if (url.endsWith("/page")) {
    pages += 1;
    return json(page());
  }
  if (url.endsWith("/contract")) return json({ ask: [], results: [] });
  if (url.endsWith("/settings")) {
    if (refusal !== null) return json({ detail: refusal }, 422);
    kept = JSON.parse(init!.body as string).values;
    saved.push(kept);
    return json(page());
  }
  if (url.endsWith("/admin/mcp/chat"))
    return new Promise((resolve) => {
      turns.push({
        headers: init!.headers as Record<string, string>,
        body: JSON.parse(init!.body as string),
        answer: (...events) =>
          act(async () =>
            resolve(
              new Response(events.map((e) => `data: ${JSON.stringify(e)}\n\n`).join(""), {
                status: 200,
              }),
            ),
          ),
      });
    });
  throw new Error(`nothing answers ${url}`);
}

const how = (over: object = {}) => ({
  tables: ["users", "inquiries"],
  joins: [
    {
      left: { table: "inquiries", column: "user_id" },
      right: { table: "users", column: "id" },
    },
  ],
  left_out: [],
  terms: [],
  by_name_only: false,
  model_input: {
    tables_named: 9,
    tables_described: 2,
    attempts: 1,
    run_errors: 0,
    terms: 0,
    passages: 0,
    rows: 0,
  },
  row_security: { roles: ["analyst"], applied: false, tables: [] },
  ...over,
});
interface Rows {
  columns: string[];
  rows: Record<string, unknown>[];
}
const BY_USER: Rows = {
  columns: ["name", "inquiries"],
  rows: [
    { name: "Frank Lee", inquiries: 5 },
    { name: "Carol White", inquiries: 1 },
  ],
};
const PETS: Rows = {
  columns: ["id", "name", "species", "breed_name", "price", "available"],
  rows: [
    ["Rex", "dog", "Labrador", "120.50", true],
    ["Tom", "cat", "Siamese", "80.00", false],
  ].map(([name, species, breed_name, price, available], i) => ({
    id: i + 1,
    name,
    species,
    breed_name,
    price,
    available,
  })),
};
const queryOf = (language: string, result: unknown = null) => ({
  query: `${language} query`,
  error: null,
  result,
});
const refused = (language: string) => ({
  query: null,
  error: `Not available: no ${language}`,
  result: null,
});

/** What the agent's turn sends for an answer: what its step says beside the rows, then the results. */
function answer(rows: Rows, over: Partial<MadeDetail> = {}) {
  const made: MadeDetail = {
    queries: { sql: queryOf("sql", rows), cypher: refused("cypher") },
    how: how() as MadeDetail["how"],
    elapsed_ms: 343,
    route: "engine",
    ...over,
  };
  return [
    { type: "made", call: "c1", ...made },
    {
      type: "results",
      version: {
        shows: "All rows",
        changed: "New",
        at: "2026-12-25T10:00:00Z",
        results: {
          answer: {
            type: "rows",
            columns: rows.columns,
            value: rows.rows,
            made_by: {
              call: "c1",
              tool: "generate_explore_queries",
              statement: "sql query",
              command: null,
              total_rows: rows.rows.length,
              truncated: false,
            },
          },
          summary: { type: "text", value: "What they say." },
        },
        now: { shows: "All rows" },
      },
    },
    { type: "done" },
  ];
}

const went: { path: string; state: unknown } = { path: "", state: null };
function Elsewhere() {
  const { pathname, state } = useLocation();
  useEffect(() => void Object.assign(went, { path: pathname, state }), [pathname, state]);
  return null;
}

const tree = () => (
  <Routes>
    <Route path="/agents/:name" element={<AgentPage />} />
    <Route path="*" element={<Elsewhere />} />
  </Routes>
);

function open() {
  return render(tree(), { initialEntries: [`/agents/${NAME}`] });
}

/** The one place to type: the question box, and the conversation's own once there is one. */
const prompt = () =>
  screen.queryByTestId("agent-question") ??
  within(screen.getByTestId("agent-conversation")).getByRole("textbox");

async function askFor(text: string): Promise<Turn> {
  const before = turns.length;
  await screen.findByTestId("agent-results");
  await userEvent.type(prompt(), `${text}{Enter}`);
  await waitFor(() => expect(turns).toHaveLength(before + 1));
  return turns[before];
}

/** The page with `text` asked and answered. */
async function askedAnd(text: string, rows: Rows, over: Partial<MadeDetail> = {}) {
  const drawn = open();
  await (await askFor(text)).answer(...answer(rows, over));
  await screen.findByTestId("agent-answer-heading");
  return drawn;
}

const card = () => within(screen.getByTestId("agent-result-answer"));
const tab = (language: string) => screen.getByTestId(`agent-query-tab-${language}`);
const state = (language: string) =>
  screen.getByTestId(`agent-query-state-${language}`).getAttribute("data-state");
const isOpen = (language: string) => tab(language).getAttribute("aria-selected") === "true";

beforeEach(() => {
  localStorage.clear();
  sessionStorage.clear();
  resetPollyHintsForTest();
  removeStored("nl-language");
  idb.clear();
  kept = {};
  strictFixed = false;
  saved = [];
  refusal = null;
  pages = 0;
  acting.roles = "analyst,steward";
  turns = [];
  fetchNlExamples.mockReset().mockResolvedValue(EXAMPLES);
  vi.spyOn(globalThis, "fetch").mockImplementation(async (url, init) =>
    answered(String(url), init),
  );
});
afterEach(() => vi.restoreAllMocks());

describe("the question box", () => {
  it("holds the domains, the role, Strict, the languages and the send button", async () => {
    open();
    expect(await screen.findByRole("heading", { name: "Ask your data" })).toBeInTheDocument();
    const box = within(screen.getByTestId("agent-question-box"));
    for (const id of [
      "agent-question",
      "agent-value-domains",
      "agent-role",
      "agent-value-strict",
      "agent-value-languages",
      "agent-ask",
    ])
      expect(box.getByTestId(id)).toBeInTheDocument();
    // Drawn there and nowhere else.
    expect(screen.getAllByTestId("agent-value-strict")).toHaveLength(1);
  });

  it("changes the domain scope from its chip, and no domain is all of them", async () => {
    open();
    const chip = await screen.findByTestId("agent-value-domains");
    expect(chip).toHaveTextContent("Domains (2/2)");
    await userEvent.click(chip);
    await userEvent.click(await screen.findByTestId("navbar-domain-item-support"));
    await waitFor(() => expect(saved).toEqual([{ domains: ["sales"] }]));
    await waitFor(() => expect(chip).toHaveTextContent("Domains (1/2)"));
    expect(fetchNlExamples).toHaveBeenLastCalledWith("analyst,steward", new Set(["sales"]), "en");
    await userEvent.click(await screen.findByTestId("navbar-domain-item-sales"));
    await waitFor(() => expect(saved.at(-1)).toEqual({}));
    await waitFor(() => expect(chip).toHaveTextContent("Domains (2/2)"));
  });

  it("keeps a setting apart from the others, which follow the agent", async () => {
    open();
    await userEvent.click(await screen.findByTestId("agent-value-strict"));
    await waitFor(() => expect(saved).toEqual([{ strict: false }]));
    await waitFor(() => expect(screen.getByTestId("agent-value-strict")).not.toBeChecked());
    await userEvent.click(screen.getByTestId("agent-value-languages"));
    await userEvent.click(await screen.findByTestId("agent-value-languages-grpc"));
    await waitFor(() =>
      expect(saved.at(-1)).toEqual({
        strict: false,
        languages: LANGUAGES.filter((l) => l !== "grpc"),
      }),
    );
  });

  it("holds Strict on for a role that may only use approved relationships, and says so", async () => {
    strictFixed = true;
    kept = { strict: false }; // the person last chose non-strict, as another role
    open();
    const strict = await screen.findByTestId("agent-value-strict");
    expect(strict).toBeChecked();
    expect(strict).toBeDisabled();
    await userEvent.hover(strict.closest("span") as HTMLElement);
    expect(await screen.findByText("This role may only use approved relationships")).toBeTruthy();
  });

  it("is free for a role that may bypass the relationship guard, from the person's own choice", async () => {
    kept = { strict: false }; // the person last chose non-strict
    open();
    const strict = await screen.findByTestId("agent-value-strict");
    expect(strict).not.toBeChecked();
    expect(strict).not.toBeDisabled();
    await userEvent.click(strict);
    // Back at its default, the choice is left out and follows the agent.
    await waitFor(() => expect(saved).toEqual([{}]));
    await waitFor(() => expect(screen.getByTestId("agent-value-strict")).toBeChecked());
  });

  it("takes Strict as the roles now acted as hold it", async () => {
    const { rerender } = open();
    const free = await screen.findByTestId("agent-value-strict");
    expect(free).not.toBeDisabled();
    expect(pages).toBe(1);
    strictFixed = true;
    acting.roles = "analyst";
    rerender(tree());
    await waitFor(() => expect(pages).toBe(2));
    await waitFor(() => expect(screen.getByTestId("agent-value-strict")).toBeDisabled());
    expect(screen.getByTestId("agent-value-strict")).toBeChecked();
  });

  it("asks as the selected set of roles, in the header alone", async () => {
    open();
    const turn = await askFor("how many pets");
    expect(turn.headers["x-provisa-role"]).toBe("analyst,steward");
    expect(turn.body).not.toHaveProperty("role");
    expect(turn.body.agent).toBe(NAME);
    expect(turn.body.messages.at(-1)!.content).toBe("how many pets");
  });

  it("sends on Enter alone, and empties the box for the next", async () => {
    open();
    const input = await screen.findByTestId("agent-question");
    await userEvent.type(input, "pets{Enter}");
    await waitFor(() => expect(turns).toHaveLength(1));
    expect(turns[0].body.messages.at(-1)!.content).toBe("pets");
    expect(prompt()).toHaveValue("");
  });

  it("sends on Cmd or Ctrl+Enter, once", async () => {
    open();
    const input = await screen.findByTestId("agent-question");
    await userEvent.type(input, "show me{Shift>}{Enter}{/Shift}pets");
    expect(input).toHaveValue("show me\npets");
    expect(turns).toHaveLength(0);
    await userEvent.type(input, "{Control>}{Enter}{/Control}");
    await waitFor(() => expect(turns).toHaveLength(1));
    expect(turns[0].body.messages.at(-1)!.content).toBe("show me\npets");
  });

  it("opens the guidance from its link only", async () => {
    open();
    const link = await screen.findByRole("button", { name: "How to write a good question" });
    expect(screen.queryByText(/Synonyms often work/)).not.toBeInTheDocument();
    await userEvent.click(link);
    expect(
      await screen.findByText(
        "Synonyms often work, but the names in your model are the most accurate (Orders rather than purchases)",
      ),
    ).toBeInTheDocument();
  });

  it("sends a chosen example, and leaves what is in the box", async () => {
    open();
    await userEvent.type(await screen.findByTestId("agent-question"), "something else");
    await userEvent.click(await screen.findByRole("button", { name: EXAMPLES[1] }));
    await waitFor(() => expect(turns).toHaveLength(1));
    expect(turns[0].body.messages.at(-1)!.content).toBe(EXAMPLES[1]);
    // In the conversation's box, the one place to type now.
    expect(screen.queryByTestId("agent-question")).not.toBeInTheDocument();
    expect(prompt()).toHaveValue("something else");
  });
});

describe("the example questions", () => {
  const shown = () =>
    within(screen.getByTestId("agent-suggestions"))
      .getAllByRole("button")
      .map((e) => e.textContent);

  it("are the ones written for the role, the domains and the language", async () => {
    open();
    await screen.findByTestId("agent-suggestions");
    expect(shown()).toEqual(EXAMPLES);
    expect(
      new Set(fetchNlExamples.mock.calls.map((c) => JSON.stringify([c[0], [...c[1]], c[2]]))),
    ).toEqual(new Set([JSON.stringify(["analyst,steward", DOMAINS, "en"])]));
    // Each is a call to the model: asked once for the page, whichever view shows them.
    expect(fetchNlExamples).toHaveBeenCalledTimes(1);
    await userEvent.click(screen.getByRole("radio", { name: /^Chat/ }));
    await screen.findByTestId("agent-chat");
    await userEvent.click(screen.getByRole("radio", { name: /^Results/ }));
    await screen.findByTestId("agent-suggestions");
    expect(fetchNlExamples).toHaveBeenCalledTimes(1);
  });

  it("are not waited for: the box works before they are written", async () => {
    let written = (_: string[]) => {};
    fetchNlExamples.mockReturnValue(new Promise<string[]>((done) => (written = done)));
    open();
    await askFor("pets");
    expect(screen.queryByTestId("agent-suggestions")).not.toBeInTheDocument();
    await act(async () => written(EXAMPLES));
    expect(shown()).toEqual(EXAMPLES);
  });

  it("are left out, label and all, where none were written", async () => {
    fetchNlExamples.mockResolvedValue([]);
    open();
    await waitFor(() => expect(fetchNlExamples).toHaveBeenCalled());
    await screen.findByTestId("agent-question");
    expect(screen.queryByText("Try:")).not.toBeInTheDocument();
    expect(screen.queryByTestId("agent-suggestions")).not.toBeInTheDocument();
  });

  it("say why when they could not be written, until they can", async () => {
    fetchNlExamples.mockRejectedValue(new Error("The language model did not write any"));
    open();
    expect(await screen.findByText("The language model did not write any")).toBeInTheDocument();
    expect(screen.queryByTestId("agent-failed")).not.toBeInTheDocument();
    fetchNlExamples.mockResolvedValue(EXAMPLES);
    await act(async () => void (await i18n.changeLanguage("de")));
    try {
      await screen.findByTestId("agent-suggestions");
      expect(shown()).toEqual(EXAMPLES);
      expect(fetchNlExamples).toHaveBeenLastCalledWith("analyst,steward", new Set(DOMAINS), "de");
      expect(screen.queryByText("The language model did not write any")).not.toBeInTheDocument();
    } finally {
      await act(async () => void (await i18n.changeLanguage("en")));
    }
  });
});

describe("the answer", () => {
  it("shows a category and a number as a chart, with a Table switch", async () => {
    await askedAnd("inquiries by user", BY_USER);
    expect(screen.getByTestId("agent-answer-title")).toHaveTextContent("Inquiries by user");
    expect(screen.getByTestId("agent-answer-facts")).toHaveTextContent(
      "2 rows · 343 ms · federated",
    );
    expect(screen.getByTestId("agent-result-summary")).toHaveTextContent("What they say.");
    expect(card().getAllByTestId("nl-answer-bar")).toHaveLength(2);
    await userEvent.click(card().getByText("Table"));
    expect(card().queryAllByTestId("nl-answer-bar")).toHaveLength(0);
    expect(card().getByRole("cell", { name: "Frank Lee" })).toBeInTheDocument();
  });

  it("comes before the generated queries", async () => {
    await askedAnd("pets", PETS);
    expect(
      screen
        .getByTestId("agent-result-answer")
        .compareDocumentPosition(screen.getByTestId("agent-queries")),
    ).toBe(Node.DOCUMENT_POSITION_FOLLOWING);
  });

  it("keeps the asked question as its title while the next is typed", async () => {
    await askedAnd("pets", PETS);
    await userEvent.type(prompt(), "and owners");
    expect(screen.getByTestId("agent-answer-title")).toHaveTextContent(/^Pets$/);
  });

  it("draws nothing of an answer before there is one, and then heads it by its question", async () => {
    open();
    await screen.findByTestId("agent-question");
    expect(screen.queryByTestId("agent-result-answer")).not.toBeInTheDocument();
    expect(screen.queryByTestId("agent-result-summary")).not.toBeInTheDocument();
    await (await askFor("pets")).answer(...answer(PETS));
    expect(card().getByRole("cell", { name: "Siamese" })).toBeInTheDocument();
    // What the results now show is said under the question, where it is not the question.
    expect(screen.queryByTestId("agent-showing")).not.toBeInTheDocument();
    expect(screen.getByTestId("agent-answer-shows")).toHaveTextContent("All rows");
    expect(screen.getByTestId("agent-answer-title")).toHaveTextContent("Pets");
  });

  it("builds a second question on the first, and the chat holds both", async () => {
    const step = (id: string, name: string, is_error = false) => [
      { type: "tool_use", id, name, input: {} },
      { type: "tool_result", id, name, is_error },
    ];
    open();
    const first = await askFor("pets");
    await first.answer(...step("c1", "generate_explore_queries"), ...answer(PETS));
    await screen.findByTestId("agent-answer-heading");
    const next = await askFor("only the dogs");
    expect(next.body.messages.map((m) => m.content)).toEqual(["pets", "only the dogs"]);
    expect(next.body.showing).toEqual({ shows: "All rows" });
    await next.answer(
      ...step("c2", "generate_explore_queries", true),
      ...step("c3", "run_sql"),
      ...answer({ ...PETS, rows: PETS.rows.slice(0, 1) }),
    );
    await waitFor(() =>
      expect(screen.getByTestId("agent-answer-title")).toHaveTextContent("Only the dogs"),
    );
    await userEvent.click(screen.getByRole("radio", { name: /^Chat/ }));
    const chat = await screen.findByTestId("agent-chat");
    expect(chat).toHaveTextContent("pets");
    expect(chat).toHaveTextContent("only the dogs");
    // Each question with its own whole answer, inline.
    const updates = within(chat).getAllByTestId("agent-update");
    expect(updates).toHaveLength(2);
    for (const update of updates) {
      expect(within(update).getByTestId("agent-result-answer")).toBeInTheDocument();
      expect(within(update).getByTestId("agent-queries")).toHaveTextContent("sql query");
    }
    // And the steps it took, with it, not one list over them all.
    const steps = within(chat).getAllByTestId("chat-steps");
    expect(steps.map((s) => s.textContent)).toEqual([
      "generate_explore_queries",
      "generate_explore_queriesrun_sql",
    ]);
    expect(within(steps[1]).getAllByTestId("chat-panel-tool-error-icon")).toHaveLength(1);
    expect(screen.queryByTestId("chat-panel-tool-log")).toBeNull();
  });

  it("shows a list as a table, and its price by name once Chart is chosen", async () => {
    await askedAnd("show me pets", PETS);
    expect(card().getByRole("cell", { name: "Siamese" })).toBeInTheDocument();
    await userEvent.click(card().getByText("Chart"));
    const bars = () =>
      card()
        .getAllByTestId("nl-answer-bar")
        .map((b) => b.textContent);
    const pick = async (picker: string, column: string) => {
      await userEvent.click(card().getByRole("textbox", { name: picker }));
      const list = await screen.findByRole("listbox", { name: picker, hidden: true });
      await userEvent.click(within(list).getByRole("option", { name: column, hidden: true }));
    };
    expect(card().getByRole("list", { name: "price by name" })).toBeInTheDocument();
    expect(bars()).toEqual(["Rex120.50", "Tom80.00"]);
    await pick("By", "species");
    expect(bars()).toEqual(["dog120.50", "cat80.00"]);
    await pick("Number", "id");
    expect(bars()).toEqual(["dog1", "cat2"]);
  });

  it("switches between chart and table in the row of the card's heading", async () => {
    await askedAnd("inquiries by user", BY_USER);
    const head = () => card().getByRole("heading", { name: "Answer" }).parentElement!;
    const inHead = () =>
      [...head().querySelectorAll("[data-testid]")].map((e) => e.getAttribute("data-testid"));
    expect(inHead()).toEqual(["agent-answer-view"]);
    // An update is marked beside the title, and the switch stays after the mark.
    const fewer = { ...BY_USER, rows: BY_USER.rows.slice(0, 1) };
    await (await askFor("only Frank Lee")).answer(...answer(fewer));
    await waitFor(() => expect(inHead()).toEqual(["agent-changed-answer", "agent-answer-view"]));
    await userEvent.click(within(head()).getByLabelText("Table"));
    expect(card().getByRole("cell", { name: "Frank Lee" })).toBeInTheDocument();
    expect(within(head()).getByTestId("agent-answer-view")).toBeInTheDocument();
  });

  it("offers no pickers where there is nothing else to draw", async () => {
    await askedAnd("inquiries by user", BY_USER);
    expect(card().getByText("inquiries by name")).toBeInTheDocument();
    expect(card().queryByTestId("nl-chart-measure")).not.toBeInTheDocument();
    expect(card().queryByTestId("nl-chart-category")).not.toBeInTheDocument();
  });

  it("shows an answer with no number as a table alone, with no chart offered", async () => {
    await askedAnd("pets", { columns: ["name"], rows: [{ name: "Rex" }] });
    expect(card().getByRole("cell", { name: "Rex" })).toBeInTheDocument();
    expect(card().queryByTestId("agent-answer-view")).not.toBeInTheDocument();
    expect(card().queryByRole("radio")).not.toBeInTheDocument();
    expect(card().queryByText(/chart/i)).not.toBeInTheDocument();
  });

  it("says why there is none, in the agent's reply", async () => {
    open();
    const turn = await askFor("pets");
    await turn.answer({ type: "text", text: "There is no table of pets." }, { type: "done" });
    expect(await screen.findByTestId("agent-conversation")).toHaveTextContent(
      "There is no table of pets.",
    );
    expect(screen.queryByTestId("agent-answer-heading")).not.toBeInTheDocument();
  });

  it("says a failed turn failed, and leaves nothing of it working or answered", async () => {
    open();
    const turn = await askFor("pets");
    expect(screen.getByLabelText("Working")).toBeInTheDocument();
    await turn.answer({ type: "error", error: "The model did not answer." });
    expect(await screen.findByTestId("agent-failed")).toHaveTextContent(
      "The model did not answer.",
    );
    expect(screen.queryByLabelText("Working")).not.toBeInTheDocument();
    expect(screen.queryByTestId("agent-answer-heading")).not.toBeInTheDocument();
    expect(screen.queryByTestId("agent-queries")).not.toBeInTheDocument();
  });
});

describe("the kept conversation", () => {
  it("is there again when the page is opened again, and gone once cleared", async () => {
    const first = await askedAnd("how many owners", BY_USER);
    await waitFor(async () => expect(await readBulk(conversationKey(NAME))).toHaveLength(2));
    first.unmount();
    const second = open();
    expect(await screen.findByTestId("agent-answer-title")).toHaveTextContent("How many owners");
    expect(screen.getByTestId("agent-queries")).toHaveTextContent("sql query");
    // A question typed and not sent is there again with the answer.
    await userEvent.type(prompt(), "how many pets");
    second.unmount();
    const third = open();
    expect(await screen.findByTestId("agent-answer-title")).toHaveTextContent("How many owners");
    expect(prompt()).toHaveValue("how many pets");
    await userEvent.click(screen.getByTestId("agent-new-conversation"));
    await waitFor(async () => expect(await readBulk(conversationKey(NAME))).toBeNull());
    third.unmount();
    open();
    await screen.findByTestId("agent-question");
    expect(screen.queryByTestId("agent-answer-heading")).not.toBeInTheDocument();
  });
});

describe("the page as it was left", () => {
  const asTable = () => within(card().getByTestId("agent-answer-view")).getByLabelText("Table");

  it("shows the answer as the reader last looked at it", async () => {
    const first = await askedAnd("how many owners", BY_USER);
    expect(asTable()).not.toBeChecked();
    await userEvent.click(asTable());
    first.unmount();
    open();
    await screen.findByTestId("agent-answer-title");
    expect(asTable()).toBeChecked();
  });

  it("keeps its table sorted and grouped as the reader left it", async () => {
    const names = () =>
      card()
        .getAllByRole("row")
        .map((r) => r.firstElementChild!.textContent);
    const rows = [
      { name: "Rex", species: "dog" },
      { name: "Tom", species: "cat" },
      { name: "Ace", species: "dog" },
    ];
    const first = await askedAnd("pets", { columns: ["name", "species"], rows });
    await userEvent.click(card().getByTestId("results-group-species"));
    await userEvent.click(card().getByTestId("results-sort-name"));
    const left = names().slice(1);
    expect(left).toEqual(["species:dog(2)", "Ace", "Rex", "species:cat(1)", "Tom"]);
    first.unmount();
    open();
    await screen.findByTestId("agent-answer-title");
    expect(names().slice(1)).toEqual(left);
  });

  it("is set aside for the tour's answer and put back after it", async () => {
    const own = await askedAnd("how many owners", BY_USER);
    await waitFor(async () => expect(await readBulk(conversationKey(NAME))).toHaveLength(2));
    await userEvent.type(prompt(), "and pets");
    own.unmount();
    showDemoAnswer();
    const tour = open();
    expect(await screen.findByTestId("agent-answer-title")).toHaveTextContent(
      "How many pets per species",
    );
    expect(prompt()).toHaveValue("");
    tour.unmount();
    await restoreOwnAnswer();
    open();
    expect(await screen.findByTestId("agent-answer-title")).toHaveTextContent("How many owners");
    expect(prompt()).toHaveValue("and pets");
  });
});

describe("a turn left unfinished", () => {
  it("is not working when the page is opened again, and the kept answer stands", async () => {
    const first = await askedAnd("how many owners", BY_USER);
    await waitFor(async () => expect(await readBulk(conversationKey(NAME))).toHaveLength(2));
    await askFor("and pets");
    expect(screen.getByLabelText("Working")).toBeInTheDocument();
    first.unmount();
    open();
    expect(await screen.findByTestId("agent-answer-title")).toHaveTextContent("How many owners");
    expect(screen.queryByLabelText("Working")).not.toBeInTheDocument();
    await userEvent.type(prompt(), "pets");
    expect(screen.getByTestId("chat-panel-send")).not.toBeDisabled();
  });
});

describe("how this was answered", () => {
  const answeredHow = (over: object = {}) =>
    askedAnd("inquiries by user", BY_USER, { how: how(over) as MadeDetail["how"] });
  const answerAgain = async (over: object) => {
    const turn = await askFor("inquiries by user");
    await turn.answer(...answer(BY_USER, { how: how(over) as MadeDetail["how"] }));
    await screen.findByTestId("nl-how");
  };
  const fact = (name: string) => screen.getByTestId(`nl-how-${name}`);

  it("stands beside the answer with the tables, the joins, what was sent and the rules", async () => {
    await answeredHow();
    const explanation = screen.getByTestId("agent-explanation");
    expect(within(explanation).getByTestId("nl-how")).toBeVisible();
    expect(explanation).toHaveTextContent("How this was answered");
    // Beside the answer: the chart and the account of it share a row, half each.
    const chart = screen.getByTestId("agent-result-answer").closest("[data-widget]")!;
    const beside = explanation.closest("[data-widget]")!;
    expect([chart.getAttribute("data-width"), beside.getAttribute("data-width")]).toEqual([
      "half",
      "half",
    ]);
    expect(chart.nextElementSibling).toBe(beside);
    expect(fact("tables")).toHaveTextContent("users and inquiries");
    expect(fact("joins")).toHaveTextContent("inquiries.user_id = users.id");
    expect(fact("sent")).toHaveTextContent("Your question and the names of 9 tables");
    expect(fact("sent")).toHaveTextContent("The columns and relationships of 2 tables");
    expect(fact("sent")).toHaveTextContent("No row data");
    expect(fact("security")).toHaveTextContent("No row rule for analyst applies here");
  });

  it("closes to a bar at the side, and stays closed when the page is opened again", async () => {
    const first = await answeredHow();
    await userEvent.click(screen.getByTestId("agent-explanation-close"));
    expect(screen.queryByTestId("nl-how")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: /How this was answered/ })).toHaveAttribute(
      "aria-expanded",
      "false",
    );
    expect(screen.getByTestId("agent-result-answer")).toBeInTheDocument();
    first.unmount();
    open();
    await userEvent.click(await screen.findByTestId("agent-explanation-open"));
    expect(screen.getByTestId("nl-how")).toBeVisible();
  });

  it("names each term used and what it was taken to mean, and no list when none was", async () => {
    await answeredHow();
    expect(screen.queryByTestId("nl-how-terms")).not.toBeInTheDocument();
    const term = {
      name: "client",
      status: "draft",
      definition: "A party we serve.",
      same_as: ["customer"],
      narrower: ["active customer"],
      tables: ["accounts"],
    };
    const sent = { ...how().model_input, terms: 2, passages: 1 };
    screen.getByTestId("agent-new-conversation").click();
    await waitFor(() => expect(screen.queryByTestId("nl-how")).toBeNull());
    await answerAgain({ terms: [term], model_input: sent });
    expect(fact("terms")).toHaveTextContent(
      "client (proposed, not yet approved): A party we serve.",
    );
    expect(fact("terms")).toHaveTextContent("Same as customer");
    expect(fact("terms")).toHaveTextContent("Includes active customer");
    expect(fact("terms")).toHaveTextContent("Read from accounts");
    expect(fact("sent")).toHaveTextContent("The definitions of 2 terms");
    expect(fact("sent")).toHaveTextContent("1 passage of the reference library");
  });

  it("says when terms were matched by name only", async () => {
    await answeredHow({ by_name_only: true });
    expect(fact("terms")).toHaveTextContent("matched by name only");
  });

  it("does not say no row data was sent once a failed run's error was", async () => {
    await answeredHow({
      model_input: {
        tables_named: 9,
        tables_described: 2,
        attempts: 3,
        run_errors: 1,
        terms: 0,
        passages: 0,
      },
    });
    expect(fact("sent")).toHaveTextContent("The errors of 2 earlier attempts");
    expect(fact("sent")).toHaveTextContent("can quote a value from your data");
    expect(fact("sent")).not.toHaveTextContent("No row data");
  });

  it("names the tables a rule limits, and the rule only when the server gives it", async () => {
    const limited = (rule: string | null) => ({
      row_security: { roles: ["analyst"], applied: true, tables: [{ table: "users", rule }] },
    });
    await answeredHow(limited(null));
    expect(fact("security")).toHaveTextContent("Row rules for analyst apply to users");
    expect(fact("security").querySelector("code, pre")).toBeNull();
    screen.getByTestId("agent-new-conversation").click();
    await waitFor(() => expect(screen.queryByTestId("nl-how")).toBeNull());
    await answerAgain(limited("region = 'east'"));
    expect(fact("security")).toHaveTextContent("users: region = 'east'");
  });

  it("says rows are limited by a rule on a table it does not name", async () => {
    await answeredHow({ row_security: { roles: ["analyst"], applied: true, tables: [] } });
    expect(fact("security")).toHaveTextContent("Row rules for analyst apply here");
  });

  it("names a join by another condition by its tables", async () => {
    await answeredHow({
      joins: [{ left: { table: "a", column: null }, right: { table: "b", column: null } }],
    });
    expect(fact("joins")).toHaveTextContent("a and b, by a condition other than equal columns");
  });

  it("lists at the table the served columns the answer leaves out, and none when there are none", async () => {
    await answeredHow();
    expect(screen.queryByTestId("agent-columns-left-out")).not.toBeInTheDocument();
    screen.getByTestId("agent-new-conversation").click();
    await waitFor(() => expect(screen.queryByTestId("nl-how")).toBeNull());
    await answerAgain({
      left_out: [{ table: "employees", columns: ["department", "hire_date", "ssn"] }],
    });
    const card = screen.getByTestId("agent-result-answer");
    expect(within(card).getByTestId("agent-columns-left-out")).toHaveTextContent(
      "Columns not shown: department, hire_date, and ssn",
    );
  });

  it("names the table of each column left out where the answer shows several", async () => {
    await answeredHow({
      left_out: [
        { table: "employees", columns: ["ssn"] },
        { table: "shifts", columns: ["id", "starts"] },
      ],
    });
    expect(screen.getByTestId("agent-columns-left-out")).toHaveTextContent(
      "Columns not shown: employees (ssn) and shifts (id, starts)",
    );
  });

  it("counts the rows the agent read to write its answer", async () => {
    await answeredHow({ model_input: { ...how().model_input, rows: 2 } });
    expect(fact("sent")).toHaveTextContent("2 rows of the answer");
    expect(fact("sent")).not.toHaveTextContent("No row data");
  });

  it("is a line for an answer with no account of it", async () => {
    await askedAnd("inquiries by user", BY_USER, { how: null });
    expect(screen.queryByTestId("nl-how")).not.toBeInTheDocument();
    expect(screen.getByTestId("agent-explanation")).toHaveTextContent(
      "from generate explore queries, 2 rows",
    );
  });
});

describe("the language tabs", () => {
  it("each say whether their query is ready or not available, and only those made are there", async () => {
    await askedAnd("pets", PETS);
    expect([state("sql"), state("cypher")]).toEqual(["ready", "unavailable"]);
    expect(tab("sql")).toHaveAccessibleName("SQL, ready");
    expect(tab("cypher")).toHaveAccessibleName("Cypher, not available");
    expect(screen.queryByTestId("agent-query-tab-grpc")).toBeNull();
  });

  it("open the first that is ready", async () => {
    await askedAnd("pets", PETS, {
      queries: { sql: refused("sql"), graphql: queryOf("graphql"), cypher: queryOf("cypher") },
    });
    expect(isOpen("graphql")).toBe(true);
    expect(screen.getByTestId("agent-copy-graphql")).toBeInTheDocument();
    expect(getStored("nl-language")).toBeNull();
  });

  it("stay on the language the reader chose, on this visit and the next", async () => {
    const { unmount } = await askedAnd("pets", PETS);
    await userEvent.click(tab("cypher"));
    expect(isOpen("cypher")).toBe(true);
    unmount();
    open();
    await screen.findByTestId("agent-answer-heading");
    expect(isOpen("cypher")).toBe(true);
  });

  it("show the open language's own error, and nothing to open", async () => {
    await askedAnd("pets", PETS);
    await userEvent.click(tab("cypher"));
    expect(screen.getByTestId("agent-query-cypher")).toHaveTextContent("Not available: no cypher");
    expect(screen.queryByTestId("agent-open-cypher")).not.toBeInTheDocument();
  });

  it.each([
    ["sql", "/sql", "sql"],
    ["graphql", "/query", "query"],
    ["cypher", "/graph", "query"],
    ["grpc", "/grpc", "grpcMethod"],
    ["jsonapi", "/jsonapi", "jsonapiUrl"],
    ["openapi", "/openapi", "openApiUrl"],
  ])("open a %s query in %s", async (language, path, key) => {
    await askedAnd("pets", PETS, {
      queries: Object.fromEntries(LANGUAGES.map((l) => [l, queryOf(l)])),
    });
    await userEvent.click(tab(language));
    await userEvent.click(screen.getByTestId(`agent-open-${language}`));
    expect(went.path).toBe(path);
    expect(went.state).toMatchObject({ [key]: `${language} query` });
  });
});

describe("the answer's rules", () => {
  const answer = (...rows: Record<string, unknown>[]) => ({ columns: Object.keys(rows[0]), rows });
  const first = (of: ReturnType<typeof answer>) => {
    const columns = chartColumns(of);
    return columns && { ...chartShape(columns), opens: opensAsChart(of, columns) };
  };

  it("opens on a category and a number; an exact decimal arrives as text", () => {
    expect(
      first(answer({ product: "Bed", revenue: "5.60" }, { product: "Toy", revenue: null })),
    ).toEqual({ category: "product", measure: "revenue", opens: true });
    // Counts of 0 and 1 are not taken for a yes/no flag here.
    expect(first(answer({ user: "Ann", pets: 0 }, { user: "Bo", pets: 1 }))).toEqual({
      category: "user",
      measure: "pets",
      opens: true,
    });
  });

  it("draws the first number that is no key or flag, by the first name", () => {
    const priceByName = { category: "name", measure: "price", opens: false };
    expect(first(PETS)).toEqual(priceByName);
    const flagged = { id: 7, owner_id: 3, available: 1, species: "dog", name: "Rex", price: 5 };
    expect(first(answer(flagged, { ...flagged, available: 0 }))).toEqual(priceByName);
    expect(first(answer({ petId: 7, species: "dog", paid: 5 }))).toEqual({
      category: "species",
      measure: "paid",
      opens: false,
    });
    expect(first(answer({ "p.id": 7, "p.name": "Rex", "p.price": 5 }))).toEqual({
      category: "p.name",
      measure: "p.price",
      opens: false,
    });
  });

  it("offers the key and the flag last, and never a nested value", () => {
    expect(chartColumns(answer({ id: 7, up: 1, name: "Rex", owner: { id: 1 }, price: 5 }))).toEqual(
      {
        measures: ["price", "up", "id"],
        categories: ["name", "up", "price", "id"],
      },
    );
  });

  it("charts nothing without a number that is no key, and a column to draw it by", () => {
    expect(chartColumns({ columns: ["a", "b"], rows: [] })).toBeNull();
    expect(chartColumns(answer({ a: "x", b: "y" }))).toBeNull();
    expect(chartColumns(answer({ a: { x: 1 }, b: 2 }))).toBeNull();
    expect(chartColumns(answer({ name: "Rex", id: 7 }))).toBeNull();
    expect(chartColumns(answer({ total: 12 }))).toBeNull();
  });

  it("swaps the two columns when one takes the other's", () => {
    const columns = { measures: ["year", "revenue"], categories: ["year", "revenue"] };
    const shape = chartShape(columns);
    const swapped = { measure: "revenue", category: "year" };
    expect(shape).toEqual({ measure: "year", category: "revenue" });
    expect(withMeasure(shape, "revenue")).toEqual(swapped);
    expect(withCategory(shape, "year", columns)).toEqual(swapped);
    expect(
      withCategory({ measure: "year", category: "name" }, "year", {
        measures: ["year", "revenue"],
        categories: ["name", "year", "revenue"],
      }),
    ).toEqual(swapped);
  });

  it("draws every bar from zero, negatives to its other side", () => {
    expect(barsOf([3, "-1", null])).toEqual([
      { start: 25, length: 75 },
      { start: 0, length: 25 },
      null,
    ]);
    expect(barsOf([0, 0])).toEqual([
      { start: 0, length: 0 },
      { start: 0, length: 0 },
    ]);
  });
});

describe("a Polly hint on a similar question asked again (REQ-2432)", () => {
  const mark = () => screen.queryByTestId("polly-hint-mark");
  const openBesidePolly = () =>
    render(
      <>
        {tree()}
        <ChatPanel />
      </>,
      { initialEntries: [`/agents/${NAME}`] },
    );
  const settled = () => act(() => new Promise<void>((r) => setTimeout(r, 20)));

  it("shows nothing for a first question, and sparkles for a similar one asked again", async () => {
    openBesidePolly();
    await (await askFor("How many pets per species?")).answer(...answer(PETS));
    await settled();
    expect(mark()).toBeNull();
    await askFor("how many pets for each species");
    await waitFor(() => expect(mark()?.getAttribute("data-hint")).toBe("ask-again"));
    expect(screen.getByTestId("polly-hint-announce").textContent).toBe(
      "Polly can work out this question with you, step by step.",
    );
  });

  it("shows nothing for a different question", async () => {
    openBesidePolly();
    await (await askFor("How many pets per species?")).answer(...answer(PETS));
    await askFor("List every customer in Ohio");
    await settled();
    expect(mark()).toBeNull();
  });
});
