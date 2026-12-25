// Copyright (c) 2026 Kenneth Stott
// Canary: f0b20524-c37f-4034-8cae-d5b51bf049d5
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2427: the question box, the example chips, the answer first with how it was reached beside it,
// and one tab per language with its own state.

import { describe, it, expect, vi, beforeEach } from "vitest";
import { act, render, screen, waitFor, within } from "../../test-utils/render";
import userEvent from "@testing-library/user-event";
import type { NlBranchEvent } from "../../api/admin";
import { getStored, setStored } from "../../lib/browserStorage";
import { writeBulk } from "../../lib/bulkStorage";
import { kept } from "../../lib/resultWithQuery";
import { EMPTY_BRANCH, answerOf, barsOf, chartShape, everyBranch } from "../nl/answer";

vi.mock("../../context/AuthContext", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../context/AuthContext")>()),
  useAuth: () => ({
    capabilities: ["chat", "query_development"],
    role: { id: "analyst" },
    actingRoles: "analyst",
    availableRoles: [{ id: "analyst" }],
    selectedRole: { id: "analyst" },
    derivedRoles: [],
    selectedDerivedRoles: [],
  }),
}));
const toggleDomain = vi.hoisted(() => vi.fn());
const checkedDomains = vi.hoisted(() => new Set(["sales"]));
vi.mock("../../context/DomainFilterContext", () => ({
  useDomainFilter: () => ({
    domains: ["sales", "support"],
    checkedDomains,
    domainsEnabled: true,
    toggleDomain,
  }),
}));

const submitNlQuery = vi.hoisted(() => vi.fn());
const stream = vi.hoisted(() => ({
  branch: (_: unknown) => {},
  done: (_: string) => {},
}));
vi.mock("../../api/admin", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../api/admin")>()),
  fetchNlMode: async () => ({ non_strict: false }),
  submitNlQuery,
  streamNlResult: (
    _job: string,
    onBranch: (e: NlBranchEvent) => void,
    onDone: (state: string) => void,
  ) => {
    stream.branch = onBranch as (e: unknown) => void;
    stream.done = onDone;
    return () => {};
  },
}));

import { NlPage } from "../NlPage";

const answered = (target: string, result: unknown = null) => ({
  target,
  query: `${target} query`,
  result,
  error: null,
  elapsed_ms: 343,
  route: "engine",
});
const how = (over: object = {}) => ({
  tables: ["users", "inquiries"],
  joins: [
    {
      left: { table: "inquiries", column: "user_id" },
      right: { table: "users", column: "id" },
    },
  ],
  terms: [],
  by_name_only: false,
  model_input: {
    tables_named: 9,
    tables_described: 2,
    attempts: 1,
    run_errors: 0,
    terms: 0,
    passages: 0,
  },
  row_security: { roles: ["analyst"], applied: false, tables: [] },
  ...over,
});
const refused = (target: string) => ({
  target,
  query: null,
  result: null,
  error: `Not available: no ${target}`,
  elapsed_ms: null,
  route: null,
});
const BY_USER = {
  columns: ["name", "inquiries"],
  rows: [
    { name: "Frank Lee", inquiries: 5 },
    { name: "Carol White", inquiries: 1 },
  ],
};
const send = (event: unknown) => act(async () => stream.branch(event));
const tab = (target: string) => screen.getByTestId(`nl-tab-${target}`);
const state = (target: string) =>
  screen.getByTestId(`nl-tab-state-${target}`).getAttribute("data-state");
const isOpen = (target: string) => tab(target).getAttribute("aria-selected") === "true";

async function askFor(text: string) {
  await userEvent.type(screen.getByTestId("nl-question-input"), text);
  await userEvent.click(screen.getByTestId("nl-submit-button"));
  await screen.findByTestId("nl-answer");
}

beforeEach(async () => {
  localStorage.clear();
  submitNlQuery.mockReset().mockResolvedValue({ job_id: "j1" });
  toggleDomain.mockReset();
  await writeBulk("nl-branches", null);
});

describe("the question box", () => {
  it("holds the domains, the role, Strict and the send button", () => {
    render(<NlPage />);
    expect(screen.getByRole("heading", { name: "Ask your data" })).toBeInTheDocument();
    const box = within(screen.getByTestId("nl-ask"));
    for (const id of [
      "nl-question-input",
      "nl-domains-trigger",
      "nl-role-trigger",
      "nl-strict-toggle",
      "nl-submit-button",
    ])
      expect(box.getByTestId(id)).toBeInTheDocument();
  });

  it("changes the domain scope from its chip", async () => {
    render(<NlPage />);
    await userEvent.click(screen.getByTestId("nl-domains-trigger"));
    await userEvent.click(await screen.findByTestId("navbar-domain-item-support"));
    expect(toggleDomain).toHaveBeenCalledWith("support");
  });

  it("sends on Cmd or Ctrl+Enter; Enter alone adds a line", async () => {
    render(<NlPage />);
    const input = screen.getByTestId("nl-question-input");
    await userEvent.type(input, "show me{Enter}pets");
    expect(input).toHaveValue("show me\npets");
    expect(submitNlQuery).not.toHaveBeenCalled();
    await userEvent.type(input, "{Control>}{Enter}{/Control}");
    await waitFor(() => expect(submitNlQuery).toHaveBeenCalledTimes(1));
    expect(submitNlQuery.mock.calls[0][0]).toBe("show me\npets");
  });

  it("opens the guidance from its link only", async () => {
    render(<NlPage />);
    expect(screen.queryByText(/not synonyms/)).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "How to write a good question" }));
    expect(
      await screen.findByText(
        "Use the names of your entities, not synonyms (Orders, not purchases)",
      ),
    ).toBeInTheDocument();
  });

  it("fills the box with a chosen example and sends that example", async () => {
    render(<NlPage />);
    await userEvent.type(screen.getByTestId("nl-question-input"), "something else");
    await userEvent.click(
      screen.getByRole("button", { name: "Top 5 products by revenue, last 30 days" }),
    );
    expect(screen.getByTestId("nl-question-input")).toHaveValue(
      "Top 5 products by revenue, last 30 days",
    );
    await waitFor(() => expect(submitNlQuery).toHaveBeenCalled());
    expect(submitNlQuery.mock.calls[0][0]).toBe("Top 5 products by revenue, last 30 days");
  });
});

describe("the answer card", () => {
  it("shows a category and a number as a chart, with a Table switch", async () => {
    render(<NlPage />);
    await askFor("inquiries by user");
    await send(answered("sql", BY_USER));
    expect(screen.getByTestId("nl-answer-title")).toHaveTextContent("Inquiries by user");
    expect(screen.getByTestId("nl-answer-facts")).toHaveTextContent("2 rows · 343 ms · federated");
    const card = within(screen.getByTestId("nl-answer"));
    expect(card.getAllByTestId("nl-answer-bar")).toHaveLength(2);
    await userEvent.click(card.getByText("Table"));
    expect(card.queryAllByTestId("nl-answer-bar")).toHaveLength(0);
    expect(card.getByRole("cell", { name: "Frank Lee" })).toBeInTheDocument();
  });

  it("comes before the generated queries", async () => {
    render(<NlPage />);
    await askFor("pets");
    const answer = screen.getByTestId("nl-answer");
    const queries = screen.getByTestId("nl-queries");
    expect(answer.compareDocumentPosition(queries)).toBe(Node.DOCUMENT_POSITION_FOLLOWING);
  });

  it("keeps the asked question as its title when the box is edited", async () => {
    render(<NlPage />);
    await askFor("pets");
    await userEvent.type(screen.getByTestId("nl-question-input"), " and owners");
    expect(screen.getByTestId("nl-answer-title")).toHaveTextContent(/^Pets$/);
  });

  it("shows any other shape as a table and offers no chart", async () => {
    render(<NlPage />);
    await askFor("pets");
    await send(answered("sql", { columns: ["name"], rows: [{ name: "Rex" }] }));
    const card = within(screen.getByTestId("nl-answer"));
    expect(card.getByRole("cell", { name: "Rex" })).toBeInTheDocument();
    expect(card.getByRole("radio", { name: "Chart" })).toBeDisabled();
  });

  it("says why there is none", async () => {
    render(<NlPage />);
    await askFor("pets");
    await send(refused("sql"));
    await send(refused("cypher"));
    expect(screen.getByTestId("nl-answer-none")).toHaveTextContent("Not available: no sql");
  });

  it("says a failed job failed", async () => {
    render(<NlPage />);
    await askFor("pets");
    await act(async () => stream.done("failed"));
    expect(screen.getByTestId("nl-global-error")).toHaveTextContent(
      "The question could not be answered",
    );
    expect(state("sql")).toBe("unavailable");
  });
});

describe("how this was answered", () => {
  const answeredHow = async (over: object = {}) => {
    render(<NlPage />);
    await askFor("inquiries by user");
    await send({ ...answered("sql", BY_USER), how: how(over) });
  };
  const fact = (name: string) => screen.getByTestId(`nl-how-${name}`);

  it("stands beside the answer with the tables, the joins, what was sent and the rules", async () => {
    await answeredHow();
    expect(
      within(screen.getByTestId("nl-answer")).getByRole("complementary", {
        name: "How this was answered",
      }),
    ).toBeInTheDocument();
    expect(fact("tables")).toHaveTextContent("users and inquiries");
    expect(fact("joins")).toHaveTextContent("inquiries.user_id = users.id");
    expect(fact("sent")).toHaveTextContent("Your question and the names of 9 tables");
    expect(fact("sent")).toHaveTextContent("The columns and relationships of 2 tables");
    expect(fact("sent")).toHaveTextContent("No row data");
    expect(fact("security")).toHaveTextContent("No row rule for analyst applies here");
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
    await send({ ...answered("sql", BY_USER), how: how({ terms: [term], model_input: sent }) });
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
    await send({ ...answered("sql", BY_USER), how: how(limited("region = 'east'")) });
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

  it("is not shown for an answer with no account of it", async () => {
    render(<NlPage />);
    await askFor("inquiries by user");
    await send({ ...answered("sql", BY_USER), how: null });
    expect(screen.queryByTestId("nl-how")).not.toBeInTheDocument();
  });
});

describe("the language tabs", () => {
  it("each say whether their query is working, ready or not available", async () => {
    render(<NlPage />);
    await askFor("pets");
    await send(answered("sql"));
    await send(refused("cypher"));
    expect([state("sql"), state("cypher"), state("grpc")]).toEqual([
      "ready",
      "unavailable",
      "working",
    ]);
    expect(tab("sql")).toHaveAccessibleName("SQL, ready");
    expect(tab("cypher")).toHaveAccessibleName("Cypher, not available");
    expect(tab("grpc")).toHaveAccessibleName("gRPC, generating");
  });

  it("open the first to be ready, and later ones do not move it", async () => {
    render(<NlPage />);
    await askFor("pets");
    await send(refused("sql"));
    await send(answered("graphql"));
    expect(isOpen("graphql")).toBe(true);
    await send(answered("cypher"));
    expect(isOpen("graphql")).toBe(true);
    expect(screen.getByTestId("nl-copy-button-graphql")).toBeInTheDocument();
    expect(screen.getByTestId("nl-open-button-graphql")).toBeInTheDocument();
    expect(getStored("nl-language")).toBeNull();
  });

  it("stay on the language the reader chose, on this visit and the next", async () => {
    const { unmount } = render(<NlPage />);
    await askFor("pets");
    await userEvent.click(tab("cypher"));
    await send(answered("sql"));
    expect(isOpen("cypher")).toBe(true);
    unmount();
    render(<NlPage />);
    await userEvent.click(screen.getByTestId("nl-submit-button"));
    await screen.findByTestId("nl-answer");
    await send(answered("sql"));
    expect(isOpen("cypher")).toBe(true);
  });

  it("show the open language's own error", async () => {
    render(<NlPage />);
    await askFor("pets");
    await send(refused("grpc"));
    await userEvent.click(tab("grpc"));
    expect(screen.getByTestId("nl-branch-panel-grpc")).toHaveTextContent("Not available: no grpc");
    expect(screen.queryByTestId("nl-open-button-grpc")).not.toBeInTheDocument();
  });

  it("come back with a kept answer; one left working is not working any more", async () => {
    setStored("nl-question", "pets");
    await writeBulk(
      "nl-branches",
      kept("pets", {
        ...everyBranch({ ...EMPTY_BRANCH, loading: true }),
        cypher: { query: "MATCH (p:Pets) RETURN p", result: null, error: null, loading: false },
      }),
    );
    render(<NlPage />);
    expect(await screen.findByText("MATCH (p:Pets) RETURN p")).toBeInTheDocument();
    expect(isOpen("cypher")).toBe(true);
    expect(state("sql")).toBe("unavailable");
  });
});

describe("the answer's rules", () => {
  const branch = (over: object) => ({ ...EMPTY_BRANCH, ...over });

  it("waits for SQL, and takes Cypher's rows only once SQL has none", () => {
    const cypher = branch({ query: "c", result: BY_USER });
    const waiting = { ...everyBranch(EMPTY_BRANCH), sql: branch({ loading: true }), cypher };
    expect(answerOf(waiting).state).toBe("working");
    expect(answerOf({ ...waiting, sql: branch({ error: "no" }) })).toMatchObject({
      state: "answered",
      branch: cypher,
    });
  });

  it("charts exact decimals, which arrive as text", () => {
    const rows = [
      { product: "Bed", revenue: "5.60" },
      { product: "Toy", revenue: null },
    ];
    expect(chartShape({ columns: ["product", "revenue"], rows })).toEqual({
      category: "product",
      measure: "revenue",
    });
  });

  it("charts nothing else", () => {
    expect(chartShape({ columns: ["a", "b"], rows: [] })).toBeNull();
    expect(chartShape({ columns: ["a", "b"], rows: [{ a: 1, b: 2 }] })).toBeNull();
    expect(chartShape({ columns: ["a", "b"], rows: [{ a: "x", b: "y" }] })).toBeNull();
    expect(chartShape({ columns: ["a", "b"], rows: [{ a: { x: 1 }, b: 2 }] })).toBeNull();
    expect(chartShape({ columns: ["a", "b", "c"], rows: [{ a: "x", b: 1, c: 2 }] })).toBeNull();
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
