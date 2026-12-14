// Copyright (c) 2026 Kenneth Stott
// Canary: 6802c534-a304-4e30-84bb-231913336154
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2282 (A SEARCH PAGE): the page runs provisa.search_text and lists its rows as they came; the
// question and the tables are in the address; the navbar's Domains picker says which domains are
// searched, and a link naming domains ticks them there; a
// result opens its row, a document's its section, a mention its entity; what could not be searched
// is said in words, and so is what is not set up.

import { beforeEach, describe, expect, it, vi } from "vitest";
import userEvent from "@testing-library/user-event";
import { useLocation } from "react-router-dom";
import { act, render, screen, waitFor, within } from "../../../test-utils/render";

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
const scope = { vectorModel: true, tagged: true, columns: [NOTES, LINES, SECTIONS] };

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
    ranked_by: "meaning+keyword",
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
const sent = () => runSql.mock.calls.map(([sql]) => sql as string);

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
  runSql.mockReset();
  runSql.mockImplementation(async (sql: string) => {
    if (sql.includes("provisa.search_text(")) return { columns: [], rows: answers };
    if (sql.includes("library_sections"))
      return { columns: [], rows: [{ documentId: "d-4", heading: "Fees", page: 2 }] };
    return { columns: [], rows: [{ id: 1, body: "The supplier delivered late again", due: null }] };
  });
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => new Response(JSON.stringify(served), { status: 200 })),
  );
});

describe("the Search page (REQ-2282)", () => {
  it("asks the question through provisa.search_text and keeps its rows' order", async () => {
    const user = userEvent.setup();
    open("/context/search");
    expect(screen.getByTestId("search-prompt")).toBeInTheDocument();
    expect(runSql).not.toHaveBeenCalled();
    await user.type(screen.getByTestId("search-question"), "what's late?{Enter}");
    const rows = await screen.findAllByTestId("search-hit");
    expect(sent()).toEqual(["select * from provisa.search_text('what''s late?', 20, '', '')"]);
    expect(runSql.mock.calls[0][1]).toBe("developer");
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

  it("links each entity to its row on the Entities page, and a term to its own", async () => {
    open("/context/search?q=late");
    const [first] = await screen.findAllByTestId("search-hit");
    const links = within(first).getAllByTestId("search-mention");
    expect(links.map((l) => [l.textContent, l.getAttribute("href")])).toEqual([
      ["Acme Corp", "/context/entities?tab=map&of=supplier&row=acme"],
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
    expect(runSql).not.toHaveBeenCalled();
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
    expect(runSql.mock.calls.at(-1)![1]).toBe("restricted");
  });

  it("says that nothing is tagged and where to tag", async () => {
    served = { vectorModel: true, tagged: false, columns: [] };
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

  it("shows the server's refusal of a search", async () => {
    runSql.mockResolvedValue({ columns: [], rows: [], error: "refused" });
    open("/context/search?q=late");
    expect(await screen.findByTestId("search-error")).toHaveTextContent("refused");
    expect(screen.queryByTestId("search-results")).toBeNull();
  });
});
