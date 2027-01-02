// Copyright (c) 2026 Kenneth Stott
// Canary: 6802c534-a304-4e30-84bb-231913336154
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2282 (A SEARCH PAGE): the page makes provisa.search_text's call and lists its rows; the
// question and the tables are in the address; the navbar's Domains picker says which domains are
// searched, and a link naming domains ticks them there; a
// result opens its row, a document's its section, a mention its entity; what could not be searched
// is said in words, and so is what is not set up. SEARCH STREAMS BY DATABASE: each source's
// results are shown as it answers, and Cancel keeps what is shown. SCORE IS A COLUMN and ADDED ONLY
// WHEN THE READER IS QUIET: later results are added to the end of the list, or into the reader's
// sort, once the reader has left the page alone for a second.

import { beforeEach, describe, expect, it, vi } from "vitest";
import userEvent from "@testing-library/user-event";
import { useLocation } from "react-router-dom";
import { act, fireEvent, render, screen, waitFor, within } from "../../../test-utils/render";

const auth = vi.hoisted(() => ({
  capabilities: ["catalog_read", "glossary_read", "org_settings", "table_registration"],
  actingRoles: "developer",
}));
vi.mock("../../../context/AuthContext", () => ({ useAuth: () => auth }));
vi.mock("../../../context/DomainFilterContext", async () => ({
  useDomainFilter: (await import("../../../test-utils/navDomains")).useNavDomainFilter,
}));
import { navDomains } from "../../../test-utils/navDomains";
const technical = vi.hoisted(() => ({ error: undefined as Error | undefined }));
vi.mock("../../../hooks/useTagQueries", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../hooks/useTagQueries")>()),
  useTechnicalScope: () => ({
    technicalScope: {
      domains: technical.error ? [] : ["meta", "ops"],
      builtInDomains: [],
      removedTableIds: [],
    },
    loaded: technical.error === undefined,
    error: technical.error,
  }),
}));

const runSql = vi.hoisted(() => vi.fn());
vi.mock("../../../api/admin", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../api/admin")>()),
  runSql,
}));
import { SearchPage } from "../SearchPage";
import { searchTextSql } from "../../../api/searchText";

const NOTES = {
  tableId: 7,
  domainId: "sales-eu",
  domain: "sales_eu",
  table: "notes",
  column: "body",
  physicalColumn: "body",
  key: ["id"],
  section: null,
};
const LINES = {
  ...NOTES,
  tableId: 8,
  domainId: "crm",
  domain: "crm",
  table: "lines",
  column: "remark",
  physicalColumn: "remark",
  key: ["orderId", "line"],
};
const SECTIONS = {
  ...NOTES,
  tableId: 9,
  domainId: "crm",
  domain: "crm",
  table: "library_sections",
  column: "body",
  section: { document: "documentId", heading: "heading", page: "page" },
};
const scope = {
  vectorModel: true,
  tagged: true,
  documents: true,
  columns: [NOTES, LINES, SECTIONS],
};

const hit = (over: Record<string, unknown>) => ({
  domain: "sales_eu",
  table: "notes",
  column: "body",
  row_key: "1",
  snippet: "The supplier delivered late again",
  score: 0.9,
  ranked_by: "meaning+keyword",
  mentions: "[]",
  not_searched: null,
  typed: null,
  searched_as: null,
  ...over,
});
const ROWS = [
  hit({
    mentions: JSON.stringify([
      { entity: "text:entity:supplier", key: "acme", name: "Acme Corp", score: 1 },
      { entity: "text:entity:supplier", key: "acme", name: "Acme Corp", score: 1 },
      { entity: "text:term", key: "3", name: "Delivery", score: 1 },
      { entity: "text:schema", key: "7", name: "notes", score: 1 },
    ]),
  }),
  hit({
    domain: "crm",
    table: "lines",
    column: "remark",
    row_key: '["10", "2"]',
    score: 0.4,
    snippet: "Arrived after the date",
    ranked_by: "meaning",
  }),
  hit({
    domain: "crm",
    table: "library_sections",
    row_key: "s1",
    score: 0.3,
    snippet: "Late fees apply",
    ranked_by: "keyword",
  }),
];
const SKIPPED = hit({
  domain: "crm",
  table: "calls",
  column: "summary",
  row_key: null,
  snippet: null,
  score: null,
  ranked_by: null,
  mentions: null,
  not_searched: "the table declares no key, so its rows cannot be read back by key",
});

let answers: Record<string, unknown>[];
let served: typeof scope;
/** The statements the page ran, a search as the statement of the same call, in order. */
let log: string[];
const sent = () => log;

/** A search's streamed answer, written by the test; by default every row at once. */
interface Search {
  role: string;
  signal: AbortSignal;
  send: (message: Record<string, unknown>) => void;
  end: () => void;
}
let searches: Search[];
let streamed: (search: Search) => void;
let refusal: { status: number; body: Record<string, unknown> } | null;
const lastSearch = () => searches.at(-1)!;
/** A row saying a word was corrected to a name (REQ-2282, KEYWORD SEARCH). */
const corrected = (typed: string, name: string) =>
  hit({
    domain: null,
    table: null,
    column: null,
    row_key: null,
    snippet: null,
    score: null,
    ranked_by: null,
    mentions: null,
    typed,
    searched_as: name,
  });
const isHit = (r: Record<string, unknown>) => r.not_searched === null && r.typed === null;
const ATONCE = (search: Search) => {
  // What is not a hit is told at the start: the columns not searched, the words corrected.
  search.send({
    type: "start",
    sources: ["pg1"],
    rows: answers.filter((r) => !isHit(r)),
  });
  search.send({
    type: "source",
    source: "pg1",
    rows: answers.filter(isHit),
    remaining: [],
  });
  search.send({ type: "done" });
  search.end();
};
const listed = (value: string) => (value === "" ? [] : value.split(","));

function searchResponse(init: RequestInit): Response {
  const body = JSON.parse(String(init.body)) as Record<string, string | number>;
  log.push(
    searchTextSql(String(body.question), listed(String(body.domains)), listed(String(body.tables))),
  );
  expect(body.k).toBe(20);
  if (refusal !== null)
    return new Response(JSON.stringify(refusal.body), { status: refusal.status });
  const encoder = new TextEncoder();
  let writer!: ReadableStreamDefaultController<Uint8Array>;
  const stream = new ReadableStream<Uint8Array>({
    start: (c) => {
      writer = c;
    },
  });
  const signal = init.signal!;
  signal.addEventListener("abort", () => writer.error(new DOMException("aborted", "AbortError")));
  const search: Search = {
    role: (init.headers as Record<string, string>)["X-Provisa-Role"],
    signal,
    send: (message) => writer.enqueue(encoder.encode(`data: ${JSON.stringify(message)}\n\n`)),
    end: () => writer.close(),
  };
  searches.push(search);
  queueMicrotask(() => streamed(search));
  return new Response(stream, { status: 200, headers: { "Content-Type": "text/event-stream" } });
}

function Address() {
  const { pathname, search } = useLocation();
  return <output data-testid="address">{pathname + search}</output>;
}
const address = () => new URL(screen.getByTestId("address").textContent!, "http://x");
const open = (route: string) =>
  render(
    <>
      <SearchPage />
      <Address />
    </>,
    { initialEntries: [route] },
  );

beforeEach(() => {
  window.localStorage.clear();
  navDomains.reset();
  technical.error = undefined;
  auth.actingRoles = "developer";
  auth.capabilities = ["catalog_read", "glossary_read", "org_settings", "table_registration"];
  answers = [...ROWS, SKIPPED];
  served = scope;
  log = [];
  searches = [];
  streamed = ATONCE;
  refusal = null;
  runSql.mockReset();
  runSql.mockImplementation(async (sql: string) => {
    log.push(sql);
    if (sql.includes("library_sections"))
      return { columns: [], rows: [{ documentId: "d-4", heading: "Fees", page: 2 }] };
    return { columns: [], rows: [{ id: 1, body: "The supplier delivered late again", due: null }] };
  });
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) =>
      url.endsWith("/data/sql/search_text")
        ? searchResponse(init!)
        : new Response(JSON.stringify(served), { status: 200 }),
    ),
  );
});

describe("the Search page (REQ-2282)", () => {
  it("draws no page title: its help is at the foot of the section's list", () => {
    open("/context/search");
    expect(screen.queryByTestId("page-title")).toBeNull();
    expect(screen.getByTestId("search-form")).toBeInTheDocument();
  });

  it("asks the question through provisa.search_text and keeps its rows' order", async () => {
    const user = userEvent.setup();
    open("/context/search");
    expect(screen.getByTestId("search-prompt")).toBeInTheDocument();
    expect(sent()).toEqual([]);
    await user.type(screen.getByTestId("search-question"), "what's late?{Enter}");
    const rows = await screen.findAllByTestId("search-hit");
    expect(sent()).toEqual(["select * from provisa.search_text('what''s late?', 20, '', '')"]);
    expect(searches[0].role).toBe("developer");
    expect(rows.map((r) => within(r).getByTestId("search-snippet").textContent)).toEqual(
      ROWS.map((r) => r.snippet),
    );
    // The statement run is the one shown.
    expect(screen.getByTestId("search-sql")).toHaveTextContent(sent()[0]);
    expect(address().searchParams.get("q")).toBe("what's late?");
  });

  it("marks the question's words and says what found each result", async () => {
    open("/context/search?q=is%20it%20late");
    const [first, second, third] = await screen.findAllByTestId("search-hit");
    const marks = [...first.querySelectorAll("mark")].map((m) => m.textContent);
    expect(marks).toEqual(["late"]);
    const found = (row: HTMLElement) =>
      within(row)
        .getAllByTestId("search-found-by")
        .map((b) => b.textContent);
    expect(found(first)).toEqual(["Meaning", "Keyword"]);
    expect(found(second)).toEqual(["Meaning"]);
    expect(found(third)).toEqual(["Keyword"]);
    expect(first).toHaveTextContent("sales_eu · notes · body");
  });

  it("says what the server says found a result, whatever its snippet holds", async () => {
    answers = [
      // The word is in another part of a long text than the one quoted.
      hit({ row_key: "1", snippet: "Arrived after the date", ranked_by: "meaning+keyword" }),
      hit({ row_key: "2", snippet: "Translated at last", ranked_by: "meaning" }),
    ];
    open("/context/search?q=late");
    const rows = await screen.findAllByTestId("search-hit");
    expect(
      rows.map((r) =>
        within(r)
          .getAllByTestId("search-found-by")
          .map((b) => b.textContent),
      ),
    ).toEqual([["Meaning", "Keyword"], ["Meaning"]]);
  });

  it("links each entity to its row on the Entities page, and a term to its own", async () => {
    open("/context/search?q=late");
    const [first] = await screen.findAllByTestId("search-hit");
    const links = within(first).getAllByTestId("search-mention");
    expect(links.map((l) => [l.textContent, l.getAttribute("href")])).toEqual([
      ["Acme Corp", "/context/entities?entity=supplier&record=acme"],
      ["Delivery", "/context/ontology?term=3"],
    ]);
  });

  it("reads the question, domains and tables from the address", async () => {
    navDomains.set(["sales-eu", "crm"], []);
    open("/context/search?q=late&domains=crm&tables=crm.lines");
    await screen.findAllByTestId("search-hit");
    expect(screen.getByTestId("search-question")).toHaveValue("late");
    expect(sent()).toEqual(["select * from provisa.search_text('late', 20, 'crm', 'crm.lines')"]);
  });

  // Amended 2026-12-14, THE SEARCH PAGE TAKES THE NAVBAR'S DOMAINS.
  it("has no domain filter of its own", async () => {
    open("/context/search?q=late");
    await screen.findAllByTestId("search-hit");
    expect(screen.queryByLabelText("Domains", { selector: "input" })).toBeNull();
    expect(screen.getByLabelText("Tables", { selector: "input" })).toBeInTheDocument();
  });

  it("offers only the tables of the ticked domains, and puts a chosen one in the address", async () => {
    const user = userEvent.setup();
    navDomains.set(["sales-eu", "crm"], ["crm"]);
    open("/context/search?q=late");
    await screen.findAllByTestId("search-hit");
    await user.click(screen.getByLabelText("Tables", { selector: "input" }));
    await screen.findByRole("option", { name: "crm.lines", hidden: true });
    expect(screen.getAllByRole("option", { hidden: true }).map((o) => o.textContent)).toEqual([
      "crm.library_sections",
      "crm.lines",
    ]);
    await user.click(screen.getByRole("option", { name: "crm.lines", hidden: true }));
    await waitFor(() => expect(address().searchParams.get("tables")).toBe("crm.lines"));
    await waitFor(() =>
      expect(sent().at(-1)).toBe(
        "select * from provisa.search_text('late', 20, 'crm', 'crm.lines')",
      ),
    );
  });

  it("searches again when the ticked domains change", async () => {
    navDomains.set(["sales-eu", "crm"], ["sales-eu"]);
    open("/context/search?q=late");
    await screen.findAllByTestId("search-hit");
    act(() => navDomains.set(["sales-eu", "crm"], ["crm"]));
    await waitFor(() =>
      expect(sent().at(-1)).toBe("select * from provisa.search_text('late', 20, 'crm', '')"),
    );
  });

  // REQ-2141: the Context pages' picker offers no technical domain.
  it("searches no technical domain, which the picker does not offer", async () => {
    navDomains.set(["sales-eu", "crm", "meta", "ops"], ["crm", "meta", "ops"]);
    open("/context/search?q=late");
    await screen.findAllByTestId("search-hit");
    expect(sent()).toEqual(["select * from provisa.search_text('late', 20, 'crm', '')"]);
    // With none it offers ticked there is nothing to search: never every domain.
    act(() => navDomains.set(["sales-eu", "crm", "meta", "ops"], ["meta", "ops"]));
    expect(await screen.findByTestId("search-nothing-in-domains")).toBeInTheDocument();
    expect(sent()).toHaveLength(1);
  });

  it("shows why the picker's domains could not be read, and searches none", async () => {
    technical.error = new Error("scope refused");
    navDomains.set(["sales-eu", "crm"], ["crm"]);
    open("/context/search?q=late");
    expect(await screen.findByTestId("search-domains-unread")).toHaveTextContent("scope refused");
    expect(sent()).toEqual([]);
  });

  it("says when the ticked domains hold nothing searchable, and names the picker", async () => {
    navDomains.set(["sales-eu", "crm", "hr"], ["hr"]);
    open("/context/search");
    expect(await screen.findByTestId("search-nothing-in-domains")).toHaveTextContent(
      "Domains picker",
    );
    act(() => navDomains.set(["sales-eu", "crm", "hr"], ["hr", "crm"]));
    expect(screen.queryByTestId("search-nothing-in-domains")).toBeNull();
  });

  it("searches only the domains of the navbar's filter", async () => {
    navDomains.set(["sales-eu", "crm"], ["sales-eu"]);
    open("/context/search?q=late");
    await screen.findAllByTestId("search-hit");
    expect(sent()).toEqual(["select * from provisa.search_text('late', 20, 'sales_eu', '')"]);
  });

  it("ticks the domains a link names in the navbar's picker, once", async () => {
    navDomains.set(["sales-eu", "crm", "hr"], ["hr"]);
    open("/context/search?q=late&domains=crm,sales_eu,unknown");
    await screen.findAllByTestId("search-hit");
    expect([...navDomains.checked()].sort()).toEqual(["crm", "hr", "sales-eu"]);
    // Searched once, over the ticked domains: never over those ticked before the link's were.
    expect(sent()).toEqual(["select * from provisa.search_text('late', 20, '', '')"]);
    // The picker holds them from here: one unticked there stays unticked.
    expect(address().searchParams.has("domains")).toBe(false);
    expect(address().searchParams.get("q")).toBe("late");
    act(() => navDomains.set(["sales-eu", "crm", "hr"], ["hr"]));
    await waitFor(() =>
      expect(sent().at(-1)).toBe("select * from provisa.search_text('late', 20, 'hr', '')"),
    );
    expect([...navDomains.checked()]).toEqual(["hr"]);
  });

  it("says when the navbar's picker hides the domain of a chosen table, and shows it", async () => {
    const user = userEvent.setup();
    navDomains.set(["sales-eu", "crm", "hr"], ["sales-eu"]);
    open("/context/search?q=late&tables=crm.lines");
    expect(await screen.findByTestId("search-out-of-view")).toHaveTextContent("crm");
    await user.click(screen.getByTestId("search-show"));
    await waitFor(() =>
      expect(sent().at(-1)).toBe(
        "select * from provisa.search_text('late', 20, 'sales_eu,crm', 'crm.lines')",
      ),
    );
    expect(screen.queryByTestId("search-out-of-view")).toBeNull();
  });

  it("opens a result's row, read by its key as the reader", async () => {
    const user = userEvent.setup();
    open("/context/search?q=late");
    const [first, second] = await screen.findAllByTestId("search-hit");
    await user.click(within(first).getByTestId("search-snippet"));
    const row = await screen.findByTestId("search-row");
    expect(row).toHaveTextContent("The supplier delivered late again");
    expect(sent().at(-1)).toBe(`select * from "sales_eu"."notes" where cast("id" as text) = '1'`);
    expect(address().searchParams.get("hit")).toBe('["sales_eu","notes","body","1"]');
    await user.click(within(second).getByTestId("search-snippet"));
    await waitFor(() =>
      expect(sent().at(-1)).toBe(
        `select * from "crm"."lines" where cast("orderId" as text) = '10' and cast("line" as text) = '2'`,
      ),
    );
  });

  it("opens a document's result at its section", async () => {
    const user = userEvent.setup();
    open("/context/search?q=late");
    const third = (await screen.findAllByTestId("search-hit"))[2];
    await user.click(within(third).getByTestId("search-snippet"));
    await waitFor(() => expect(address().pathname).toBe("/context/documents"));
    expect(Object.fromEntries(address().searchParams)).toEqual({
      document: "d-4",
      tab: "sections",
      at: "h:Fees",
    });
    expect(sent().at(-1)).toBe(
      `select "documentId", "heading", "page" from "crm"."library_sections" where cast("id" as text) = 's1'`,
    );
  });

  it("lists the columns not searched below the results, in words", async () => {
    open("/context/search?q=late");
    const row = await screen.findByTestId("search-skipped-row");
    expect(row).toHaveTextContent("crm · calls · summary");
    expect(row).toHaveTextContent("The table declares no key, so its rows cannot be read back.");
    expect(
      screen.getByTestId("search-results").compareDocumentPosition(row) &
        Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
  });

  it("lists fewer for a role the command answers fewer rows", async () => {
    open("/context/search?q=late");
    expect(await screen.findAllByTestId("search-hit")).toHaveLength(3);
    answers = [ROWS[0]];
    act(() => {
      auth.actingRoles = "restricted";
      navDomains.set(["crm", "sales-eu"], []);
    });
    await waitFor(() => expect(screen.getAllByTestId("search-hit")).toHaveLength(1));
    expect(lastSearch().role).toBe("restricted");
  });

  it("names a document's result by its document and section in Found in", async () => {
    answers = [
      hit({
        domain: "crm",
        table: "library_sections",
        row_key: "41:1",
        snippet: "A currency transaction report is filed",
        ranked_by: "keyword",
        document: { title: "31 CFR 1010.311", heading: "Scope", page: null },
      }),
      hit({
        domain: "crm",
        table: "library_sections",
        row_key: "41:2",
        snippet: "Records are kept",
        ranked_by: "keyword",
        score: 0.2,
        document: { title: "31 CFR 1010.311", heading: null, page: 3 },
      }),
    ];
    open("/context/search?q=transaction");
    const [first, second] = await screen.findAllByTestId("search-hit");
    expect(within(first).getByTestId("search-document")).toHaveTextContent(
      "31 CFR 1010.311 · Scope",
    );
    expect(within(second).getByTestId("search-document")).toHaveTextContent(
      "31 CFR 1010.311 · Page 3",
    );
    expect(first).not.toHaveTextContent("library_sections");
  });

  it("searches the documents when nothing is tagged, without saying there is nothing", async () => {
    served = { vectorModel: true, tagged: false, documents: true, columns: [SECTIONS] };
    open("/context/search?q=late");
    expect(await screen.findAllByTestId("search-hit")).not.toHaveLength(0);
    expect(screen.queryByTestId("search-nothing-tagged")).toBeNull();
  });

  it("says that nothing is tagged and where to tag", async () => {
    served = { vectorModel: true, tagged: false, documents: false, columns: [] };
    open("/context/search");
    expect(await screen.findByTestId("search-nothing-tagged")).toBeInTheDocument();
    expect(screen.getByTestId("search-open-tables")).toHaveAttribute("href", "/tables");
    expect(screen.queryByTestId("search-no-model")).toBeNull();
  });

  it("says that no vector model is set, and still searches", async () => {
    served = { ...scope, vectorModel: false };
    open("/context/search?q=late");
    expect(await screen.findByTestId("search-no-model")).toBeInTheDocument();
    expect(screen.getByTestId("search-open-models")).toHaveAttribute("href", "/admin/ai-models");
    expect(await screen.findAllByTestId("search-hit")).toHaveLength(3);
  });

  it("says which words it also searched for as a name, and marks the name", async () => {
    answers = [
      hit({ snippet: "Renewed the Microsoft licence", ranked_by: "keyword" }),
      corrected("mircosoft", "microsoft"),
      corrected("licnse", "license"),
      corrected("licnse", "licence"),
    ];
    open("/context/search?q=mircosoft%20licnse");
    const [first] = await screen.findAllByTestId("search-hit");
    expect(screen.getAllByTestId("search-corrected").map((l) => l.textContent)).toEqual([
      "Also searched for microsoft, the closest known name to “mircosoft”.",
      "Also searched for license, licence, the closest known name to “licnse”.",
    ]);
    // The names are marked in the text as the words they stand for.
    expect([...first.querySelectorAll("mark")].map((m) => m.textContent)).toEqual([
      "Microsoft",
      "licence",
    ]);
    expect(
      within(first)
        .getAllByTestId("search-found-by")
        .map((b) => b.textContent),
    ).toEqual(["Keyword"]);
    // A row saying so is no result.
    expect(screen.getAllByTestId("search-hit")).toHaveLength(1);
  });

  it("says nothing of corrections where no word was corrected", async () => {
    open("/context/search?q=late");
    await screen.findAllByTestId("search-hit");
    expect(screen.queryByTestId("search-corrected")).toBeNull();
  });

  it("shows the server's refusal of a search", async () => {
    refusal = { status: 403, body: { detail: "refused" } };
    open("/context/search?q=late");
    expect(await screen.findByTestId("search-error")).toHaveTextContent("refused");
    expect(screen.queryByTestId("search-results")).toBeNull();
  });
});

// REQ-2282 (amended 2026-12-14, SEARCH STREAMS BY DATABASE).
describe("the Search page while its databases answer (REQ-2282)", () => {
  const snippets = () =>
    screen
      .getAllByTestId("search-hit")
      .map((r) => within(r).getByTestId("search-snippet").textContent);
  const PG2 = [
    hit({
      domain: "crm",
      table: "lines",
      column: "remark",
      row_key: '["1", "1"]',
      score: 0.95,
      snippet: "Best of all",
    }),
    hit({
      domain: "crm",
      table: "lines",
      column: "remark",
      row_key: '["1", "2"]',
      score: 0.5,
      snippet: "In between",
    }),
  ];
  let open_: Search;
  /** Writes to the answer, then lets the page read what was written. */
  const streaming = (write: () => void) =>
    act(async () => {
      write();
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
  beforeEach(() => {
    streamed = (search) => {
      open_ = search;
      search.send({ type: "start", sources: ["pg1", "pg2", null], rows: [] });
    };
  });
  const answer = (
    source: string | null,
    rows: Record<string, unknown>[],
    remaining: (string | null)[],
  ) => streaming(() => open_.send({ type: "source", source, rows, remaining }));

  it("names the databases still running, and shows the first to answer at once", async () => {
    open("/context/search?q=late");
    expect(await screen.findByTestId("search-running")).toHaveTextContent(
      "Still running: pg1, pg2, Document library",
    );
    expect(screen.queryByTestId("search-results")).toBeNull();
    await answer("pg1", [ROWS[0], ROWS[1]], ["pg2", null]);
    await waitFor(() => expect(snippets()).toEqual([ROWS[0].snippet, ROWS[1].snippet]));
    expect(screen.getByTestId("search-running")).toHaveTextContent(
      "Still running: pg2, Document library",
    );
    await streaming(() => {
      open_.send({ type: "source", source: null, rows: [], remaining: [] });
      open_.send({ type: "done" });
      open_.end();
    });
    await waitFor(() => expect(screen.queryByTestId("search-running")).toBeNull());
  });

  const FIRST = [ROWS[0].snippet, ROWS[1].snippet];
  const LATER = PG2.map((r) => r.snippet);
  /** Past the second the reader must have been quiet for, with room for a slow machine. */
  const SOON = { timeout: 4000 };
  const pause = (ms: number) =>
    act(async () => {
      await new Promise((resolve) => setTimeout(resolve, ms));
    });
  const firstAnswer = async () => {
    await screen.findByTestId("search-running");
    await answer("pg1", [ROWS[0], ROWS[1]], ["pg2", null]);
    await waitFor(() => expect(snippets()).toEqual(FIRST));
  };

  it("adds a later database's results to the end of the list with no click, the rows shown keeping their place", async () => {
    open("/context/search?q=late");
    await firstAnswer();
    // The best score of all: it does not go above the rows already shown.
    await answer("pg2", PG2, [null]);
    await waitFor(() => expect(snippets()).toEqual([...FIRST, ...LATER]), SOON);
    expect(screen.queryByTestId("search-new-results")).toBeNull();
  });

  it("adds every later result, however many are shown and however low it scores", async () => {
    const many = Array.from({ length: 20 }, (_, i) =>
      hit({ row_key: String(i), snippet: `Shown ${i}`, score: 0.9 }),
    );
    open("/context/search?q=late");
    await screen.findByTestId("search-running");
    await answer("pg1", many, ["pg2", null]);
    await answer("pg2", [{ ...PG2[1], score: 0.01 }], [null]);
    await waitFor(() => expect(snippets()).toHaveLength(21), SOON);
    expect(snippets().at(-1)).toBe("In between");
  });

  it("shows each result's score, sorts by it, and adds later results into that sort", async () => {
    const user = userEvent.setup();
    open("/context/search?q=late");
    await firstAnswer();
    const scores = () => screen.getAllByTestId("search-score").map((s) => s.textContent);
    expect(scores()).toEqual(["0.90", "0.40"]);
    await user.click(screen.getByTestId("search-sort-score"));
    expect(scores()).toEqual(["0.40", "0.90"]);
    await user.click(screen.getByTestId("search-sort-score"));
    expect(scores()).toEqual(["0.90", "0.40"]);
    await answer("pg2", PG2, [null]);
    await waitFor(() => expect(scores()).toEqual(["0.95", "0.90", "0.50", "0.40"]), SOON);
  });

  it.each([
    ["scrolls", () => fireEvent.scroll(screen.getByTestId("search-results").parentElement!)],
    ["clicks", () => fireEvent.pointerDown(screen.getAllByTestId("search-hit")[0])],
    ["types", () => fireEvent.keyDown(screen.getByTestId("search-question"), { key: "a" })],
    ["hovers or selects", () => fireEvent.pointerMove(screen.getAllByTestId("search-hit")[0])],
  ])("adds nothing while the reader %s, and adds it once they are quiet", async (_, interact) => {
    open("/context/search?q=late");
    await firstAnswer();
    interact();
    await answer("pg2", PG2, [null]);
    await pause(600);
    expect(snippets()).toEqual(FIRST);
    // Still at it: the wait starts over.
    interact();
    await pause(600);
    expect(snippets()).toEqual(FIRST);
    await waitFor(() => expect(snippets()).toEqual([...FIRST, ...LATER]), SOON);
  });

  it("adds the results that had arrived when the search is cancelled", async () => {
    const user = userEvent.setup();
    open("/context/search?q=late");
    await firstAnswer();
    fireEvent.pointerMove(screen.getAllByTestId("search-hit")[0]);
    await answer("pg2", PG2, [null]);
    await user.click(screen.getByTestId("search-cancel"));
    expect(snippets()).toEqual(FIRST);
    await waitFor(() => expect(snippets()).toEqual([...FIRST, ...LATER]), SOON);
    expect(screen.getAllByTestId("search-skipped-row").map((r) => r.textContent)).toEqual([
      "Document libraryThe search was cancelled before this database answered.",
    ]);
  });

  it("opens the result a link names when it is added after the search has ended", async () => {
    const id = JSON.stringify(["crm", "lines", "remark", '["1", "1"]']);
    open(`/context/search?q=late&hit=${encodeURIComponent(id)}`);
    await firstAnswer();
    fireEvent.pointerMove(screen.getAllByTestId("search-hit")[0]);
    await streaming(() => {
      open_.send({ type: "source", source: "pg2", rows: PG2, remaining: [] });
      open_.send({ type: "done" });
      open_.end();
    });
    await waitFor(() => expect(screen.queryByTestId("search-running")).toBeNull());
    expect(snippets()).toEqual(FIRST);
    expect(address().searchParams.get("hit")).toBe(id);
    await waitFor(() => expect(snippets()).toEqual([...FIRST, ...LATER]), SOON);
    expect(await screen.findByTestId("search-row")).toBeInTheDocument();
    expect(address().searchParams.get("hit")).toBe(id);
  });

  it("cancels: keeps the results shown, lists the unfinished databases as not searched, and stops their queries", async () => {
    const user = userEvent.setup();
    open("/context/search?q=late");
    await screen.findByTestId("search-running");
    await answer("pg1", [ROWS[0]], ["pg2", null]);
    await waitFor(() => expect(snippets()).toEqual([ROWS[0].snippet]));
    await user.click(screen.getByTestId("search-cancel"));
    // Closing the request is what stops the statements still running on the server.
    expect(open_.signal.aborted).toBe(true);
    expect(screen.queryByTestId("search-running")).toBeNull();
    expect(screen.getByTestId("search-cancelled")).toBeInTheDocument();
    expect(snippets()).toEqual([ROWS[0].snippet]);
    const skipped = screen.getAllByTestId("search-skipped-row").map((r) => r.textContent);
    expect(skipped).toEqual([
      "pg2The search was cancelled before this database answered.",
      "Document libraryThe search was cancelled before this database answered.",
    ]);
    expect(screen.queryByTestId("search-error")).toBeNull();
  });

  it("lists a failed or slow database's columns as not searched, with the reason in words", async () => {
    open("/context/search?q=late");
    await screen.findByTestId("search-running");
    const failed = {
      ...SKIPPED,
      table: "calls",
      not_searched: "its database answered with an error",
    };
    const slow = {
      ...SKIPPED,
      table: "visits",
      not_searched: "its database did not answer within the search's time limit",
    };
    const unready = {
      ...SKIPPED,
      table: "memos",
      not_searched: "its text is not ready to search yet: its embeddings have not been set up",
    };
    await answer("pg1", [ROWS[0], failed], ["pg2", null]);
    await answer("pg2", [slow, unready], [null]);
    await waitFor(() => expect(screen.getAllByTestId("search-skipped-row")).toHaveLength(3));
    expect(screen.getAllByTestId("search-skipped-row").map((r) => r.textContent)).toEqual([
      "crm · calls · summaryIts database answered with an error.",
      "crm · visits · summaryIts database did not answer within the search's time limit.",
      "crm · memos · summaryIts text is not ready to search yet: its embeddings have not been set up.",
    ]);
    expect(snippets()).toEqual([ROWS[0].snippet]);
  });

  it("shows a search's failure after it began, keeping the results shown", async () => {
    open("/context/search?q=late");
    await screen.findByTestId("search-running");
    await answer("pg1", [ROWS[0]], ["pg2", null]);
    await streaming(() => {
      open_.send({ type: "error", detail: "the engine went away", code: null, params: {} });
      open_.end();
    });
    expect(await screen.findByTestId("search-error")).toHaveTextContent("the engine went away");
    expect(snippets()).toEqual([ROWS[0].snippet]);
    expect(screen.getAllByTestId("search-skipped-row").map((r) => r.textContent)).toEqual([
      "pg2The search's answer ended before this database answered.",
      "Document libraryThe search's answer ended before this database answered.",
    ]);
    expect(screen.queryByTestId("search-running")).toBeNull();
  });

  it("says when the answer ends early, and lists the databases that never answered", async () => {
    open("/context/search?q=late");
    await screen.findByTestId("search-running");
    await answer("pg1", [ROWS[0]], ["pg2"]);
    await streaming(() => open_.end());
    expect(await screen.findByTestId("search-error")).toHaveTextContent(
      "The search's answer ended before every database had answered.",
    );
    expect(screen.getAllByTestId("search-skipped-row").map((r) => r.textContent)).toEqual([
      "pg2The search's answer ended before this database answered.",
    ]);
    expect(snippets()).toEqual([ROWS[0].snippet]);
  });

  it("stops the search it replaces", async () => {
    const user = userEvent.setup();
    open("/context/search?q=late");
    await screen.findByTestId("search-running");
    const first = open_;
    await user.clear(screen.getByTestId("search-question"));
    await user.type(screen.getByTestId("search-question"), "early{Enter}");
    await waitFor(() => expect(open_).not.toBe(first));
    expect(first.signal.aborted).toBe(true);
    expect(open_.signal.aborted).toBe(false);
  });
});
