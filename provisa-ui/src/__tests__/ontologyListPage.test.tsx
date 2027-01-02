// Copyright (c) 2026 Kenneth Stott
// Canary: ec7f7b17-9fab-4b3d-ba3f-c3269fd7e3b8
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277 (amended 2026-12-23, THE ONTOLOGY PAGE IS A LIST PAGE): with no term open the term list
// is the page, with its columns; a term opens in the panel on the right and the list narrows to the
// names; closing it finds the list as it was. A related term opens in the panel, with a way back,
// and the address follows the term shown.

import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { useState } from "react";
import { useLocation } from "react-router-dom";
import { usePanelDirty } from "../components/list/panelLeave";
import { render, screen, fireEvent, waitFor, within } from "../test-utils/render";
import { expectFilterFindsEveryCell } from "../test-utils/listFilter";
import { GlossaryTab } from "../components/admin/GlossaryTab";
import { termOptions } from "../components/admin/termLabel";
import type { GlossaryTermDetail, ListedGlossaryTerm } from "../api/glossary";

// jsdom draws no canvas: the term page's ontology snippet is tested on its own (TermDag.test.tsx).
vi.mock("../components/graph3d/OntologyGraph", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../components/graph3d/OntologyGraph")>()),
  OntologySnippet: () => null,
  OntologyView: () => <div data-testid="ontology-view" />,
}));
vi.mock("../components/admin/TermEditForm", () => ({
  TermEditForm: function Form() {
    const [typed, setTyped] = useState("");
    // As the real form says it: what is typed is unsaved.
    usePanelDirty(typed !== "", "the term");
    return <input data-testid="term-edit-form" onChange={(e) => setTyped(e.target.value)} />;
  },
}));
vi.mock("../components/admin/TermReadView", () => ({
  TermReadView: ({
    term,
    navigateToTerm,
  }: {
    term: { id: number; name: string };
    navigateToTerm: (id: number) => void;
  }) => (
    <div data-testid="term-read-view">
      {term.name}
      <button data-testid="related" onClick={() => navigateToTerm(term.id + 1)}>
        related
      </button>
    </div>
  ),
}));
vi.mock("../components/admin/FindTermsDialog", () => ({
  FindTermsDialog: () => <div data-testid="find-terms-dialog" />,
}));
vi.mock("../api/glossary", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api/glossary")>()),
  // REQ-1592: the author/expert picker's roster.
  listAttributablePeople: vi.fn(async () => []),
  listGlossaryTerms: vi.fn(),
  fetchGlossaryTerm: vi.fn(),
  fetchGlossaryFindings: vi.fn(async () => []),
}));
vi.mock("@mantine/notifications", () => ({ notifications: { show: vi.fn() } }));
const auth = { capabilities: ["glossary_read", "glossary_rw"], activeOrgId: "acme" };
vi.mock("../context/AuthContext", () => ({ useAuth: () => auth }));
const filter = {
  domains: [],
  setDomains: () => {},
  selectedDomain: "all",
  setSelectedDomain: () => {},
  checkedDomains: new Set<string>(),
  toggleDomain: () => {},
  ensureDomainChecked: () => {},
  domainsEnabled: false,
};
vi.mock("../context/DomainFilterContext", () => ({ useDomainFilter: () => filter }));

import { fetchGlossaryTerm, listGlossaryTerms } from "../api/glossary";

const term = (id: number, over: Partial<ListedGlossaryTerm> = {}): ListedGlossaryTerm => ({
  id,
  name: `term ${String(id).padStart(4, "0")}`,
  definition: `Line one of ${id}.\nLine two of ${id}.`,
  calculation_method: null,
  is_abstract: false,
  deprecated: false,
  ref_count: 0,
  table_count: 0,
  identity_gap: false,
  related_to: 0,
  findings: 0,
  status: "approved",
  status_reason: null,
  status_by: null,
  retire_on: null,
  export_excluded: false,
  retired: false,
  grounding: "not_grounded",
  agent_visible: true,
  domains: [],
  grounded_to: null,
  relationships: 0,
  ...over,
});

const ORDERS = { table_id: 7, table_name: "orders", alias: null, domain_id: "sales" };
const PROPERTY = term(1, {
  ref_count: 3,
  grounding: "grounded",
  relationships: 4,
  status: "draft",
  grounded_to: { ...ORDERS, column_name: "total", column_alias: null, edge_kind: "ref" },
});
const CLASS = term(2, {
  table_count: 1,
  grounding: "grounded",
  grounded_to: { ...ORDERS, column_name: null, column_alias: null, edge_kind: "class" },
});
const LOOSE = term(3);

const detailOf = (of: ListedGlossaryTerm) =>
  ({
    ...of,
    refs: [],
    command_refs: [],
    edges_out: [],
    edges_in: [],
    table_relationships: [],
    edges_rejected: [],
    uncovered: [],
    experts: [],
    tags: [],
    pending_on: [],
    grounding_metrics: [],
    curatable: true,
    measured_by: [],
  }) as unknown as GlossaryTermDetail;

let all: ListedGlossaryTerm[] = [];
function Address() {
  const { pathname, search } = useLocation();
  return <output data-testid="address">{pathname + search}</output>;
}
const open = (at = "/context/ontology") =>
  render(
    <>
      <GlossaryTab />
      <Address />
    </>,
    { initialEntries: [at] },
  );
const heads = () =>
  within(screen.getByTestId("glossary-list"))
    .getAllByRole("columnheader")
    .map((h) => h.textContent);
const toReviewPill = () =>
  within(screen.getByTestId("glossary-counts-to-review")).getByRole("checkbox");
const shows = (name: string) =>
  waitFor(() => expect(screen.getByTestId("term-read-view")).toHaveTextContent(name));

beforeEach(() => {
  localStorage.clear();
  auth.capabilities = ["glossary_read", "glossary_rw"];
  all = [PROPERTY, CLASS, LOOSE];
  vi.mocked(listGlossaryTerms).mockImplementation(async (q) =>
    all.filter((x) => x.name.includes(q)),
  );
  vi.mocked(fetchGlossaryTerm).mockImplementation(async (id) =>
    detailOf(all.find((x) => x.id === id)!),
  );
});
afterEach(() => vi.clearAllMocks());

describe("the Ontology page with no term open", () => {
  it("is the term list with its columns, read in one request, and no panel", async () => {
    open();
    const row = within(await screen.findByTestId("glossary-item-1"));
    expect(heads()).toEqual(["Term", "Definition", "Status", "Grounded to", "Relationships"]);
    expect(row.getByTestId("glossary-role-1")).toHaveAccessibleName("Property");
    expect(row.getByText("Line one of 1.")).toBeInTheDocument();
    expect(row.queryByText(/Line two/)).toBeNull();
    expect(row.getByTestId("glossary-status-1")).toHaveTextContent("Draft");
    expect(row.getByTestId("glossary-grounded-to-1")).toHaveTextContent("orders.totalref+2");
    expect(row.getByTestId("glossary-relationships-1")).toHaveTextContent("4");
    expect(screen.getByTestId("glossary-grounded-to-2")).toHaveTextContent(/^ordersclass$/);
    expect(screen.getByTestId("glossary-grounded-to-3")).toHaveTextContent("Not grounded");
    expect(screen.queryByTestId("glossary-panel-panel")).toBeNull();
    expect(screen.queryByText("Select a term.")).toBeNull();
    expect(fetchGlossaryTerm).not.toHaveBeenCalled();
  });

  it("holds the filters that are no pill in one line above the list", async () => {
    open();
    await screen.findByTestId("glossary-item-1");
    const line = within(screen.getByTestId("glossary-filters"));
    for (const id of [
      "glossary-grounding-filter",
      "glossary-agent-visible-only",
      "glossary-related-to-only",
    ])
      expect(line.getByTestId(id)).toBeInTheDocument();
    // A status and To review are chosen by their pills and nowhere else.
    expect(line.queryByTestId("glossary-status-filter")).toBeNull();
    expect(line.queryByText("To review")).toBeNull();
  });

  it("finds a term by every text its row shows", async () => {
    open();
    await screen.findByTestId("glossary-item-1");
    await expectFilterFindsEveryCell(screen.getByTestId("glossary-search"), () =>
      screen.getByTestId("glossary-list"),
    );
    expect(listGlossaryTerms).toHaveBeenCalledTimes(1);
  });

  it("offers the way out of a list its filters emptied", async () => {
    open("/context/ontology?panel=terms&toReview=1");
    expect(await screen.findByTestId("glossary-empty")).toHaveTextContent(
      "No terms match the search and filters.",
    );
    fireEvent.click(within(screen.getByTestId("glossary-empty")).getByRole("button"));
    expect(await screen.findByTestId("glossary-item-1")).toBeInTheDocument();
  });

  it("says who adds terms where there are none and the reader may not", async () => {
    all = [];
    auth.capabilities = ["glossary_read"];
    open();
    expect(await screen.findByTestId("glossary-empty")).toHaveTextContent("glossary_rw");
  });
});

describe("a term opened from the list", () => {
  it("opens in the panel, the list narrowed to the names and icons", async () => {
    open();
    fireEvent.click(await screen.findByTestId("glossary-item-1"));
    await shows("term 0001");
    expect(heads()).toEqual(["Term"]);
    expect(screen.getByTestId("glossary-role-2")).toBeInTheDocument();
    expect(screen.queryByTestId("glossary-grounded-to-1")).toBeNull();
    expect(screen.getByTestId("glossary-panel-title")).toHaveTextContent("term 0001");
    for (const id of ["handle", "expand", "close"])
      expect(screen.getByTestId(`glossary-panel-${id}`)).toBeInTheDocument();
    expect(screen.getByTestId("address")).toHaveTextContent("term=1");
  });

  // REQ-1387 (amended 2026-12-07, COVERAGE STATES): a term's marks carry no Draft badge, and a
  // deprecated term keeps its word.
  it("marks a name with neither its count, its approval nor its draft; a deprecated one keeps its word", async () => {
    all = [PROPERTY, CLASS, term(4, { status: "deprecated" })];
    open();
    fireEvent.click(await screen.findByTestId("glossary-item-2"));
    await shows("term 0002");
    expect(screen.getByTestId("glossary-item-1")).toHaveTextContent(/^term 0001$/);
    expect(screen.getByTestId("glossary-item-2")).toHaveTextContent(/^term 0002$/);
    expect(screen.getByTestId("glossary-status-4")).toHaveTextContent("Deprecated");
  });

  it("keeps the opened row in sight, and closes to where the full list was scrolled", async () => {
    all = Array.from({ length: 50 }, (_, i) => term(i + 1));
    const seen = vi.spyOn(Element.prototype, "scrollIntoView");
    open();
    const row = await screen.findByTestId("glossary-item-40");
    const scroller = row.closest<HTMLElement>(".table-scroll")!;
    scroller.scrollTop = 1500;
    fireEvent.click(row);
    await shows("term 0040");
    expect(seen.mock.contexts).toContain(screen.getByTestId("glossary-item-40"));
    scroller.scrollTop = 900;
    fireEvent.click(screen.getByTestId("glossary-panel-close"));
    await waitFor(() => expect(heads()).toHaveLength(5));
    expect(scroller.scrollTop).toBe(1500);
    seen.mockRestore();
  });

  it("closes to the full list at the same page, sort and filters", async () => {
    all = Array.from({ length: 120 }, (_, i) => term(i + 1, { findings: i < 110 ? 1 : 0 }));
    open();
    await screen.findByTestId("glossary-item-1");
    fireEvent.click(toReviewPill());
    fireEvent.click(screen.getByTestId("glossary-terms-sort-name"));
    fireEvent.click(screen.getByTestId("glossary-terms-sort-name"));
    fireEvent.click(within(screen.getByTestId("glossary-terms-pager")).getByText("2"));
    // Sorted by name down, the second page runs from 60 to 11.
    fireEvent.click(await screen.findByTestId("glossary-item-60"));
    await shows("term 0060");
    expect(screen.getByTestId("glossary-item-11")).toBeInTheDocument();
    fireEvent.click(screen.getByTestId("glossary-panel-close"));
    await waitFor(() => expect(screen.queryByTestId("glossary-panel-panel")).toBeNull());
    expect(heads()).toHaveLength(5);
    expect(screen.getByTestId("glossary-item-60")).toBeInTheDocument();
    expect(screen.queryByTestId("glossary-item-61")).toBeNull();
    expect(toReviewPill()).toBeChecked();
    expect(screen.getByTestId("address")).not.toHaveTextContent("term=");
  });
});

describe("a related term followed in the panel", () => {
  it("opens there with a way back to the one before, the address following", async () => {
    open("/context/ontology?term=1");
    await shows("term 0001");
    expect(screen.queryByTestId("glossary-back-to-term")).toBeNull();
    fireEvent.click(screen.getByTestId("related"));
    await shows("term 0002");
    expect(screen.getByTestId("address")).toHaveTextContent("term=2");
    fireEvent.click(screen.getByTestId("related"));
    await shows("term 0003");
    expect(screen.getByTestId("glossary-back-to-term")).toHaveTextContent("Back to term 0002");
    fireEvent.click(screen.getByTestId("glossary-back-to-term"));
    await shows("term 0002");
    expect(screen.getByTestId("address")).toHaveTextContent("term=2");
    fireEvent.click(screen.getByTestId("glossary-back-to-term"));
    await shows("term 0001");
    expect(screen.queryByTestId("glossary-back-to-term")).toBeNull();
  });

  it("asks before the way back drops what is typed in the term's form", async () => {
    open("/context/ontology?term=1");
    await shows("term 0001");
    fireEvent.click(screen.getByTestId("related"));
    await shows("term 0002");
    fireEvent.click(screen.getByTestId("glossary-edit-btn"));
    fireEvent.change(await screen.findByTestId("term-edit-form"), { target: { value: "x" } });
    fireEvent.click(screen.getByTestId("glossary-back-to-term"));
    expect(await screen.findByText(/Discard your changes/)).toBeInTheDocument();
    expect(screen.getByTestId("glossary-panel-title")).toHaveTextContent("term 0002");
    expect(screen.getByTestId("address")).toHaveTextContent("term=2");
  });

  // REQ-2277 rule 9: a term is open only while the list shows it, so one the search leaves out is
  // named above the list, and brought in from there opens with the way back.
  it("names a related term the search leaves out, and opens it with a way back once brought in", async () => {
    open("/context/ontology?term=1&search=0001");
    await shows("term 0001");
    fireEvent.click(screen.getByTestId("related"));
    expect(await screen.findByTestId("detail-out-of-list")).toHaveTextContent("term 0002");
    fireEvent.click(screen.getByTestId("detail-out-of-list-show"));
    await shows("term 0002");
    expect(screen.getByTestId("glossary-back-to-term")).toHaveTextContent("Back to term 0001");
  });

  it("has no way back once a term is picked in the list", async () => {
    open("/context/ontology?term=1");
    await shows("term 0001");
    fireEvent.click(screen.getByTestId("related"));
    await shows("term 0002");
    fireEvent.click(screen.getByTestId("glossary-item-3"));
    await shows("term 0003");
    expect(screen.queryByTestId("glossary-back-to-term")).toBeNull();
  });
});

describe("an ontology of 2,000 terms", () => {
  it("draws one page of them from one read of the list", async () => {
    all = Array.from({ length: 2000 }, (_, i) => term(i + 1));
    open();
    await screen.findByTestId("glossary-item-1");
    const rows = screen.getByTestId("glossary-list").querySelectorAll("tbody tr");
    expect(rows.length).toBeLessThanOrEqual(50);
    expect(fetchGlossaryTerm).not.toHaveBeenCalled();
  });

  it("labels the terms in time that grows with their number, not its square", () => {
    let reads = 0;
    const counted = Array.from({ length: 2000 }, (_, i) => {
      const name = `term ${i % 1990}`;
      return {
        id: i,
        domains: ["sales"],
        get name() {
          reads += 1;
          return name;
        },
      };
    });
    const options = termOptions(counted);
    expect(options[0].label).toBe("term 0 (sales)");
    expect(options[1989].label).toBe("term 1989");
    expect(reads).toBeLessThan(2000 * 10);
  });
});
