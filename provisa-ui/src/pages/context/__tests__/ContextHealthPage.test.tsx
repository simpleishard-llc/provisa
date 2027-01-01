// Copyright (c) 2026 Kenneth Stott
// Canary: 1f8c4e27-b9d6-4a30-8e52-d6a7c0b3f914
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2259: Context Health -- the steward summary with its bulk approval as the one action, and a
// card per specified signal (terms, drift, classification awaiting a decision, documents with
// reviews due, Context Sync per catalog). Every number links to the page it counts, drawn as a link
// only for a viewer holding that page's right; the Context Sync card only for a holder of its right.

import { beforeEach, describe, expect, it, vi } from "vitest";
import { act, fireEvent, render, screen, waitFor, within } from "../../../test-utils/render";
import type { GlossaryTermSummary } from "../../../api/glossary";
import type { SyncEntry } from "../../../api/syncing";

const auth = vi.hoisted(() => ({ capabilities: ["glossary_read"] as string[] }));
vi.mock("../../../context/AuthContext", () => ({ useAuth: () => auth }));
// REQ-2259 (amended 2026-12-04): the navbar Domains filter; unnarrowed unless a case sets it.
vi.mock("../../../context/DomainFilterContext", async () => ({
  useDomainFilter: (await import("../../../test-utils/navDomains")).useNavDomainFilter,
}));
import { navDomains } from "../../../test-utils/navDomains";

const api = vi.hoisted(() => ({
  listGlossaryTerms: vi.fn(),
  fetchStewardshipSummary: vi.fn(),
  fetchOntologyDrift: vi.fn(),
  fetchClassificationAwaiting: vi.fn(),
  fetchTagsLost: vi.fn(),
  fetchReviewsDue: vi.fn(),
  fetchSyncing: vi.fn(),
  fetchReview: vi.fn(),
  fetchEntities: vi.fn(),
  fetchEntityVetoes: vi.fn(),
  fetchUnresolvableTables: vi.fn(),
  fetchEntityBlocks: vi.fn(),
  fetchCrosswalkRefusals: vi.fn(),
  fetchHeldHubRows: vi.fn(),
  fetchSuspiciousRelationships: vi.fn(),
  fetchRelationshipConsistency: vi.fn(),
  fetchColumnCoverage: vi.fn(),
  draftTermFromDescription: vi.fn(),
}));
vi.mock("../../../api/glossary", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../api/glossary")>()),
  listGlossaryTerms: api.listGlossaryTerms,
  fetchStewardshipSummary: api.fetchStewardshipSummary,
  fetchOntologyDrift: api.fetchOntologyDrift,
  draftTermFromDescription: api.draftTermFromDescription,
}));
vi.mock("../../../api/contextViews", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../api/contextViews")>()),
  fetchClassificationAwaiting: api.fetchClassificationAwaiting,
  fetchTagsLost: api.fetchTagsLost,
  fetchSuspiciousRelationships: api.fetchSuspiciousRelationships,
  fetchRelationshipConsistency: api.fetchRelationshipConsistency,
  fetchColumnCoverage: api.fetchColumnCoverage,
}));
vi.mock("../../../api/entities", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../api/entities")>()),
  ...api,
}));
vi.mock("../../../api/referenceLibrary", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../api/referenceLibrary")>()),
  fetchReviewsDue: api.fetchReviewsDue,
}));
vi.mock("../../../api/syncing", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../api/syncing")>()),
  fetchSyncing: api.fetchSyncing,
  fetchReview: api.fetchReview,
}));

import { ContextHealthPage } from "../ContextHealthPage";
import { StewardshipSummary } from "../../../components/admin/StewardshipSummary";
import { expectFilterFindsEveryCell } from "../../../test-utils/listFilter";
import { blankEntry } from "../../../api/syncing";

const term = (
  id: number,
  status: GlossaryTermSummary["status"],
  grounding: GlossaryTermSummary["grounding"],
  agentVisible = false,
) =>
  ({
    id,
    name: `t${id}`,
    status,
    grounding,
    agent_visible: agentVisible,
    findings: 0,
    related_to: 0,
  }) as GlossaryTermSummary;

const entry = (id: string, extra: Partial<SyncEntry>): SyncEntry => ({
  ...blankEntry("data_catalog"),
  id,
  role: "steward",
  ...extra,
});

beforeEach(() => {
  auth.capabilities = ["glossary_read"];
  navDomains.reset();
  api.listGlossaryTerms.mockResolvedValue([
    term(1, "approved", "grounded", true),
    term(2, "approved", "grounded", true),
    term(3, "approved", "not_grounded"),
    term(4, "draft", "grounded_pending", true),
    term(5, "draft", "not_grounded"),
    term(6, "draft", "not_grounded"),
    term(7, "deprecated", "grounded"),
  ]);
  api.fetchStewardshipSummary.mockResolvedValue({
    agent_visible: [
      { term_id: 1, name: "t1", status: "approved" },
      { term_id: 2, name: "t2", status: "approved" },
      { term_id: 4, name: "t4", status: "draft" },
    ],
    waiting_on_one_approval: [],
    approved_not_grounded: [{ term_id: 3, name: "t3" }],
  });
  api.fetchOntologyDrift.mockResolvedValue({
    has_history: true,
    cutoff: "2026-11-01T00:00:00Z",
    base: { sha: "abc", committed_at: "2026-10-31T00:00:00Z" },
    terms: [],
    counts: { lost: 2, gained: 1, new: 4 },
  });
  api.fetchClassificationAwaiting.mockResolvedValue({
    tables: [{ tableId: 9, tableRef: "pg.public.customers", awaiting: 3 }],
    hidden: 2,
  });
  api.fetchTagsLost.mockResolvedValue({
    cutoff: "2026-10-01T00:00:00+00:00",
    count: 3,
    hidden: 1,
    losses: [
      {
        tableId: 9,
        tableRef: "pg.public.customers",
        column: "home_address",
        tag: "pii",
        termId: 21,
        term: "Home address",
        confirmedBy: "alice",
        confirmedAt: "2026-11-20T14:00:00+00:00",
      },
      {
        tableId: 9,
        tableRef: "pg.public.customers",
        column: "email",
        tag: "pii",
        termId: null,
        term: "Email",
        confirmedBy: null,
        confirmedAt: "2026-11-02T09:00:00+00:00",
      },
    ],
  });
  api.fetchReviewsDue.mockResolvedValue({
    documents: [{ id: 11, title: "Privacy policy", reviews: 2 }],
  });
  api.fetchColumnCoverage.mockResolvedValue({
    counts: {
      covered: 6,
      provisional: 2,
      notModeled: 3,
      uncoveredDescribed: 1,
      uncoveredUndescribed: 1,
    },
    percent: 80,
    target: null,
    uncovered: [
      { tableId: 9, tableRef: "pg.public.customers", column: "notes", described: true },
      { tableId: 9, tableRef: "pg.public.customers", column: "misc", described: false },
    ],
    hidden: 2,
  });
  api.fetchSyncing.mockResolvedValue({
    entries: [
      entry("collibra", {
        last_run: {
          id: "collibra",
          provider: "collibra",
          ok: false,
          published: {},
          total_published: 0,
          errors: [
            { asset: "a", message: "refused" },
            { asset: "b", message: "refused" },
          ],
        },
      }),
      entry("purview", { last_run: null }),
      entry("owl", { type: "ontology", direction: "import", role: null }),
    ],
  });
  api.fetchSuspiciousRelationships.mockResolvedValue({
    suspicious: [
      {
        check: "name_kinds_disagree",
        relationships: ["org-parent", "team-org"],
        name: "REPORTS_TO",
        count: 2,
        sample: [],
        kinds: ["hierarchical", "related"],
      },
      {
        check: "hierarchy_cycle",
        relationships: ["org-parent"],
        name: null,
        count: 1,
        sample: [[1, 2, 3]],
        kinds: [],
      },
      {
        check: "lookup_key_missing",
        relationships: ["order-status"],
        name: null,
        count: 12,
        sample: ["X1", "X2"],
        kinds: [],
      },
    ],
    unread: 1,
    scheduled: {
      ran_at: "2026-12-03T04:00:00Z",
      counts: {
        name_kinds_disagree: 1,
        lookup_key_repeats: 2,
        lookup_key_missing: 1,
        hierarchy_cycle: 0,
        two_parents: 0,
        one_to_one_repeats: 0,
        one_side_repeats: 0,
      },
      unread: 0,
    },
  });
  api.fetchRelationshipConsistency.mockResolvedValue({
    uncovered: {
      count: 3,
      pairs: [
        {
          terms: [1, 4],
          names: ["Party", "Order"],
          specific: false,
          count: 3,
          relationships: ["o-c", "o-s"],
        },
        {
          terms: [2, 4],
          names: ["Customer", "Order"],
          specific: true,
          count: 1,
          relationships: ["o-c"],
        },
        {
          terms: [3, 4],
          names: ["Supplier", "Order"],
          specific: true,
          count: 2,
          relationships: ["o-s"],
        },
      ],
    },
    unstated: [
      {
        from_term_id: 5,
        from_name: "Invoice",
        to_term_id: 4,
        to_name: "Order",
        rel_type: "PART_OF",
      },
    ],
    no_entity_edges: [
      {
        from_term_id: 5,
        from_name: "Invoice",
        to_term_id: 2,
        to_name: "Customer",
        rel_type: "RELATED_TO",
      },
    ],
    waiting: { count: 2, relationships: [{ id: "o-d", terms: [{ id: 6, name: "Shipment" }] }] },
    proposed: [
      {
        from_term_id: 4,
        from_name: "Order",
        to_term_id: 2,
        to_name: "Customer",
        rel_type: "RELATED_TO",
      },
    ],
    keyed: ["Ticket"],
  });
  api.fetchEntityVetoes.mockResolvedValue({
    vetoes: [
      {
        entity: "party",
        domain_id: "registry",
        key_space: "lei",
        joined_by: "n||acme corp",
        score: 0,
        rows: [
          {
            hub_key: "k1",
            source_table: "gleif",
            source_column: "lei",
            raw_value: "LEI-1",
            name: "Acme Corp",
          },
          {
            hub_key: "k2",
            source_table: "gleif",
            source_column: "lei",
            raw_value: "LEI-2",
            name: null,
          },
        ],
      },
    ],
    hidden_count: 2,
  });
  api.fetchEntities.mockResolvedValue({
    can_create: true,
    entities: [
      { name: "party", kind: "resolved", domains: ["crm"] },
      { name: "inquiry", kind: "keyed", domains: ["sales"] },
      { name: "order", kind: "keyed", domains: [] },
    ],
  });
  api.fetchUnresolvableTables.mockResolvedValue({
    tables: [
      {
        entity: "party",
        domain_id: "crm",
        table_id: 4,
        table_name: "contacts",
        columns: ["full_name"],
      },
    ],
    hidden_count: 1,
  });
  api.fetchEntityBlocks.mockResolvedValue({
    blocks: [
      {
        entity: "party",
        domain_id: "crm",
        block_key: "first_token",
        block_value: "john",
        size: 1200,
        size_limit: 1000,
      },
    ],
    hidden_count: 1,
  });
  api.fetchCrosswalkRefusals.mockResolvedValue({ refusals: [], hidden_count: 0 });
  api.fetchHeldHubRows.mockResolvedValue({ held: [], hidden_count: 0 });
  api.fetchReview.mockImplementation(async (id: string) => {
    if (id === "purview") throw new Error("reading 'purview' failed: timed out");
    return { id, total: 5 };
  });
});

const count = async (testId: string) => screen.findByTestId(testId);

describe("Context Health's cards, from real reads", () => {
  // REQ-2277 (amended 2026-12-24): no title and no empty header above the page's first content.
  it("starts with the steward summary, with no page title above it", async () => {
    render(<ContextHealthPage />, { initialEntries: ["/context/health"] });
    const summary = await screen.findByTestId("glossary-stewardship");
    expect(document.querySelector(".page-header, [data-testid='page-title']")).toBeNull();
    expect(screen.getByTestId("context-health").firstElementChild).toContainElement(summary);
  });

  it("counts terms visible to AI, approved from data, reaching no data, and drafts", async () => {
    render(<ContextHealthPage />);
    expect(await count("health-terms-agent-visible")).toHaveTextContent("3");
    expect(screen.getByTestId("health-terms-from-data")).toHaveTextContent("2");
    expect(screen.getByTestId("health-terms-no-data")).toHaveTextContent("1");
    expect(screen.getByTestId("health-terms-drafts")).toHaveTextContent("3");
  });

  it("counts the grounding drift this period, and says when there is no history", async () => {
    const view = render(<ContextHealthPage />);
    expect(await count("health-drift-lost")).toHaveTextContent("2");
    expect(screen.getByTestId("health-drift-gained")).toHaveTextContent("1");
    expect(screen.getByTestId("health-drift-new")).toHaveTextContent("4");
    view.unmount();
    api.fetchOntologyDrift.mockResolvedValue({
      has_history: false,
      cutoff: "2026-11-01T00:00:00Z",
      base: null,
      terms: null,
      counts: null,
    });
    render(<ContextHealthPage />);
    expect(await screen.findByTestId("health-drift-no-history")).toBeInTheDocument();
    expect(screen.queryByTestId("health-drift-lost")).not.toBeInTheDocument();
  });

  it("counts detections awaiting a decision, naming only tables the viewer reads", async () => {
    render(<ContextHealthPage />);
    expect(await count("health-classification-total")).toHaveTextContent("5");
    expect(screen.getByTestId("health-classification-table-9")).toHaveTextContent(
      "pg.public.customers",
    );
    expect(screen.getByTestId("health-classification-hidden")).toHaveTextContent("2");
  });

  it("lists the documents with reviews due", async () => {
    render(<ContextHealthPage />);
    expect(await count("health-documents-total")).toHaveTextContent("1");
    expect(screen.getByTestId("health-documents-11")).toHaveTextContent("Privacy policy");
  });

  it("counts this period's confirmed tag losses and lists each, naming only readable columns", async () => {
    render(<ContextHealthPage />);
    expect(await count("health-tags-lost-total")).toHaveTextContent("3");
    const first = screen.getByTestId("health-tags-lost-0");
    expect(within(first).getByTestId("health-tags-lost-column-0")).toHaveTextContent(
      "pg.public.customers.home_address",
    );
    expect(within(first).getByTestId("health-tags-lost-tag-0")).toHaveTextContent("pii");
    expect(within(first).getByTestId("health-tags-lost-term-0")).toHaveTextContent("Home address");
    expect(first).toHaveTextContent("alice");
    // A loss no member signed names no one; a term since deleted is its name alone.
    const second = screen.getByTestId("health-tags-lost-1");
    expect(second).not.toHaveTextContent("alice");
    expect(within(second).getByTestId("health-tags-lost-term-1").tagName).toBe("SPAN");
    expect(screen.getByTestId("health-tags-lost-hidden")).toHaveTextContent("1");
    expect(screen.queryByTestId("health-tags-lost-unrecorded")).not.toBeInTheDocument();
  });

  it("shows a card's read refused in words, the other cards unaffected", async () => {
    api.fetchReviewsDue.mockRejectedValue(new Error("Reviews due failed (500)"));
    render(<ContextHealthPage />);
    expect(await screen.findByTestId("health-documents-error")).toHaveTextContent("500");
    expect(await count("health-terms-drafts")).toHaveTextContent("3");
  });
});

// REQ-1387 (amended 2026-12-07, COVERAGE STATES): the four coverage states, the percentage over
// the columns that are not not-modeled, the operator's target only when set, and the uncovered
// columns, each linked to its column.
describe("Context Health's ontology coverage", () => {
  it("counts the four states, the uncovered split into described and undescribed", async () => {
    render(<ContextHealthPage />);
    expect(await count("health-coverage-percent")).toHaveTextContent("80%");
    expect(screen.getByTestId("health-coverage-covered")).toHaveTextContent("6");
    expect(screen.getByTestId("health-coverage-provisional")).toHaveTextContent("2");
    expect(screen.getByTestId("health-coverage-not-modeled")).toHaveTextContent("3");
    expect(screen.getByTestId("health-coverage-uncovered-described")).toHaveTextContent("1");
    expect(screen.getByTestId("health-coverage-uncovered-undescribed")).toHaveTextContent("1");
  });

  it("lists each uncovered column the viewer reads, saying whether it is described", async () => {
    render(<ContextHealthPage />);
    const list = await count("health-coverage-uncovered");
    expect(within(list).getByTestId("health-coverage-column-9-notes")).toHaveTextContent(
      "pg.public.customers.notes",
    );
    expect(list).toHaveTextContent("described");
    expect(list).toHaveTextContent("undescribed");
    expect(screen.getByTestId("health-coverage-hidden")).toHaveTextContent("2");
  });

  it("compares with the target only when the operator set one", async () => {
    render(<ContextHealthPage />);
    await count("health-coverage-percent");
    expect(screen.queryByTestId("health-coverage-target")).not.toBeInTheDocument();
    api.fetchColumnCoverage.mockResolvedValue({
      counts: {
        covered: 1,
        provisional: 0,
        notModeled: 0,
        uncoveredDescribed: 0,
        uncoveredUndescribed: 1,
      },
      percent: 50,
      target: 75,
      uncovered: [],
      hidden: 0,
    });
    render(<ContextHealthPage />);
    expect(await count("health-coverage-target")).toHaveTextContent("75%");
  });

  it("says there is nothing to cover rather than a percentage of nothing", async () => {
    api.fetchColumnCoverage.mockResolvedValue({
      counts: {
        covered: 0,
        provisional: 0,
        notModeled: 2,
        uncoveredDescribed: 0,
        uncoveredUndescribed: 0,
      },
      percent: null,
      target: null,
      uncovered: [],
      hidden: 0,
    });
    render(<ContextHealthPage />);
    expect(await count("health-coverage-percent")).toHaveTextContent("No columns to cover");
    expect(screen.queryByTestId("health-coverage-uncovered")).not.toBeInTheDocument();
  });

  // REQ-1387 (amended 2026-12-07): a described uncovered column is offered as a draft property
  // term whose definition is its description, in one action; the steward then confirms it.
  it("offers a described uncovered column as a draft term, and an undescribed one nothing", async () => {
    auth.capabilities = ["glossary_read", "glossary_rw"];
    render(<ContextHealthPage />);
    const list = await count("health-coverage-uncovered");
    expect(within(list).getByTestId("health-coverage-draft-9-notes")).toBeInTheDocument();
    expect(within(list).queryByTestId("health-coverage-draft-9-misc")).not.toBeInTheDocument();
  });

  it("drafts the term in one action and reads the coverage again", async () => {
    auth.capabilities = ["glossary_read", "glossary_rw"];
    api.draftTermFromDescription.mockResolvedValue({ id: 41, name: "customer note" });
    render(<ContextHealthPage />);
    const list = await count("health-coverage-uncovered");
    const reads = api.fetchColumnCoverage.mock.calls.length;
    fireEvent.click(within(list).getByTestId("health-coverage-draft-9-notes"));
    await waitFor(() =>
      expect(api.draftTermFromDescription).toHaveBeenCalledWith({
        table_id: 9,
        column_name: "notes",
      }),
    );
    await waitFor(() => expect(api.fetchColumnCoverage.mock.calls.length).toBeGreaterThan(reads));
  });

  it("shows the refusal when the draft is refused", async () => {
    auth.capabilities = ["glossary_read", "glossary_rw"];
    api.draftTermFromDescription.mockRejectedValue(
      new Error("a term named 'customer note' already exists in domain 'sales'"),
    );
    render(<ContextHealthPage />);
    const list = await count("health-coverage-uncovered");
    fireEvent.click(within(list).getByTestId("health-coverage-draft-9-notes"));
    expect(await screen.findByTestId("health-coverage-draft-error")).toHaveTextContent(
      "already exists",
    );
  });

  it("offers no draft to a viewer who may not change the glossary", async () => {
    render(<ContextHealthPage />);
    const list = await count("health-coverage-uncovered");
    expect(within(list).queryByTestId("health-coverage-draft-9-notes")).not.toBeInTheDocument();
  });
});

// REQ-2259: each Terms count opens the Ontology page's term list (never its graph) filtered to
// exactly the terms it counts; glossaryUrlFilters.test.tsx opens the list at each of these.
describe("each Terms count links to the list it counts", () => {
  it.each([
    ["health-terms-agent-visible", "/context/ontology?panel=terms&agentVisible=1"],
    ["health-terms-from-data", "/context/ontology?panel=terms&status=approved&grounding=grounded"],
    [
      "health-terms-no-data",
      "/context/ontology?panel=terms&status=approved&grounding=not_grounded",
    ],
    ["health-terms-drafts", "/context/ontology?panel=terms&status=draft"],
  ])("%s opens %s", async (testId, href) => {
    render(<ContextHealthPage />);
    expect(await count(testId)).toHaveAttribute("href", href);
  });
});

// REQ-2144, REQ-2259: an enterprise's term sets run long, so the stewardship summary's three
// sets are standard lists -- sortable, under a filter, each term an entity link, at a fixed height
// that scrolls.
describe("the stewardship summary's three lists", () => {
  beforeEach(() => {
    auth.capabilities = ["glossary_read"];
    api.fetchStewardshipSummary.mockResolvedValue({
      agent_visible: [
        { term_id: 2, name: "Revenue", status: "approved" },
        { term_id: 1, name: "Churn", status: "approved" },
        { term_id: 4, name: "Margin", status: "draft" },
      ],
      waiting_on_one_approval: [
        { term_id: 8, name: "Gross margin", approve: [{ term_id: 4, name: "Margin" }] },
        { term_id: 9, name: "Bookings", approve: [{ term_id: 5, name: "Order" }] },
      ],
      approved_not_grounded: [
        { term_id: 3, name: "Lifetime value" },
        { term_id: 10, name: "Attrition" },
      ],
    });
  });

  const LISTS = [
    ["stewardship-agent-visible", [1, 4, 2]],
    ["stewardship-waiting", [9, 8]],
    ["stewardship-approved-not-grounded", [10, 3]],
  ] as const;

  const rowsOf = (list: string) =>
    within(screen.getByTestId(list))
      .getAllByTestId(new RegExp(`^${list}-row-\\d+$`))
      .map((r) => Number(r.getAttribute("data-testid")!.split("-").pop()));

  it.each(LISTS)("%s lists its terms by name, each an entity link", async (list, ids) => {
    render(<ContextHealthPage />);
    await screen.findByTestId(list);
    expect(rowsOf(list)).toEqual(ids);
    for (const id of ids) {
      expect(screen.getByTestId(`${list}-term-${id}`)).toHaveAttribute(
        "href",
        `/context/ontology?term=${id}`,
      );
    }
    expect(screen.getByTestId(`${list}-count`)).toHaveTextContent(String(ids.length));
  });

  it.each(LISTS)("%s sorts by its name column", async (list, ids) => {
    render(<ContextHealthPage />);
    await screen.findByTestId(list);
    // Opened ascending by name; the header turns it descending.
    fireEvent.click(within(screen.getByTestId(list)).getByTestId(`${list}-sort-term`));
    expect(rowsOf(list)).toEqual([...ids].reverse());
  });

  it.each(LISTS)("%s keeps a fixed height and scrolls", async (list) => {
    render(<ContextHealthPage />);
    const scroll = await screen.findByTestId(`${list}-scroll`);
    expect(scroll).toHaveStyle({ height: "280px", overflowY: "auto" });
  });

  it.each(LISTS)("%s finds each term by every text its row shows", async (list) => {
    render(<StewardshipSummary canEdit={false} onApproved={() => {}} />);
    await screen.findByTestId(list);
    await expectFilterFindsEveryCell(screen.getByTestId(`${list}-filter`), () =>
      screen.getByTestId(list),
    );
  });

  it("narrows each list by its own filter, kept in the URL", async () => {
    render(<ContextHealthPage />);
    await screen.findByTestId("stewardship-agent-visible");
    fireEvent.change(screen.getByTestId("stewardship-agent-visible-filter"), {
      target: { value: "rev" },
    });
    expect(rowsOf("stewardship-agent-visible")).toEqual([2]);
    // The other lists are not narrowed by it.
    expect(rowsOf("stewardship-approved-not-grounded")).toEqual([10, 3]);
    // A waiting term is found by the draft whose approval grounds it, too.
    fireEvent.change(screen.getByTestId("stewardship-waiting-filter"), {
      target: { value: "order" },
    });
    expect(rowsOf("stewardship-waiting")).toEqual([9]);
  });

  // REQ-2277 (amended 2026-12-20): the list with a status column counts each status.
  it("counts the terms AI sees by status, and narrows to a status chip", async () => {
    render(<ContextHealthPage />);
    const strip = await screen.findByTestId("stewardship-agent-visible-counts");
    expect(within(strip).getByTestId("stewardship-agent-visible-counts-total")).toHaveTextContent(
      "All3",
    );
    expect(
      within(strip).getByTestId("stewardship-agent-visible-counts-approved"),
    ).toHaveTextContent("Approved2");
    expect(within(strip).getByTestId("stewardship-agent-visible-counts-draft")).toHaveTextContent(
      "Draft1",
    );
    fireEvent.click(within(strip).getByRole("checkbox", { name: /Draft/ }));
    await waitFor(() => expect(rowsOf("stewardship-agent-visible")).toEqual([4]));
    // The other lists are not narrowed by it.
    expect(rowsOf("stewardship-approved-not-grounded")).toEqual([10, 3]);
  });

  it("opens with the filters a link names", async () => {
    render(<ContextHealthPage />, { initialEntries: ["/context/health?noDataSearch=attr"] });
    await screen.findByTestId("stewardship-approved-not-grounded");
    expect(screen.getByTestId("stewardship-approved-not-grounded-filter")).toHaveValue("attr");
    expect(rowsOf("stewardship-approved-not-grounded")).toEqual([10]);
  });

  it("names the drafts whose approval grounds a waiting term, as links", async () => {
    render(<ContextHealthPage />);
    expect(await screen.findByTestId("stewardship-waiting-approve-8-4")).toHaveAttribute(
      "href",
      "/context/ontology?term=4",
    );
  });

  it("says None. for an empty list", async () => {
    api.fetchStewardshipSummary.mockResolvedValue({
      agent_visible: [],
      waiting_on_one_approval: [],
      approved_not_grounded: [],
    });
    render(<ContextHealthPage />);
    expect(await screen.findByTestId("stewardship-waiting-empty")).toHaveTextContent("None.");
  });
});

describe("links are drawn only for the right their page asks (REQ-2259)", () => {
  it("a glossary reader follows the term and document counts, not the drift report or tables", async () => {
    render(<ContextHealthPage />);
    expect(await count("health-documents-11")).toHaveAttribute(
      "href",
      "/context/documents?document=11",
    );
    expect(screen.getByTestId("health-classification-total")).toHaveAttribute(
      "href",
      "/context/classification",
    );
    expect(screen.getByTestId("health-documents-total")).toHaveAttribute(
      "href",
      "/context/documents?reviewsDue=1",
    );
    // Observability opens the Ontology quality report; table_registration the table's page.
    expect(await count("health-drift-lost")).not.toHaveAttribute("href");
    expect(screen.getByTestId("health-drift-lost").tagName).toBe("SPAN");
    expect(screen.getByTestId("health-classification-table-9")).not.toHaveAttribute("href");
    // The Tags lost count links to the Tags page; the column to its table page, a right it lacks.
    expect(await count("health-tags-lost-total")).toHaveAttribute("href", "/context/tags");
    expect(screen.getByTestId("health-tags-lost-column-0").tagName).toBe("SPAN");
  });

  it("draws the Tags lost count as plain text for a viewer without the Tags page's right", async () => {
    auth.capabilities = [];
    render(<ContextHealthPage />);
    expect(await count("health-tags-lost-total")).toHaveTextContent("3");
    expect(screen.getByTestId("health-tags-lost-total").tagName).toBe("SPAN");
    expect(screen.getByTestId("health-tags-lost-term-0").tagName).toBe("SPAN");
  });

  it("a holder of the report's and the table page's rights follows those links too", async () => {
    auth.capabilities = ["glossary_read", "observability", "table_registration"];
    render(<ContextHealthPage />);
    expect(await count("health-drift-lost")).toHaveAttribute(
      "href",
      "/admin/reports?report=ontology_quality",
    );
    expect(screen.getByTestId("health-classification-table-9")).toHaveAttribute(
      "href",
      "/tables?table=9&section=quality",
    );
    expect(await count("health-tags-lost-column-0")).toHaveAttribute(
      "href",
      "/tables?table=9&section=columns&column=home_address",
    );
  });

  it("draws no Context Sync card and reads no syncing for a viewer without its right", async () => {
    render(<ContextHealthPage />);
    await count("health-terms-drafts");
    expect(screen.queryByTestId("health-sync")).not.toBeInTheDocument();
    expect(api.fetchSyncing).not.toHaveBeenCalled();
  });

  it("offers the bulk approval only to a curator", async () => {
    render(<ContextHealthPage />);
    await screen.findByTestId("glossary-stewardship");
    expect(screen.queryByTestId("glossary-bulk-approve-btn")).not.toBeInTheDocument();
  });
});

describe("Context Sync per catalog, for a holder of its right", () => {
  beforeEach(() => {
    auth.capabilities = ["glossary_read", "glossary_rw", "org_settings"];
  });

  it("shows each catalog's differences waiting, its last sync and its failures", async () => {
    render(<ContextHealthPage />);
    const collibra = await screen.findByTestId("health-sync-collibra");
    expect(within(collibra).getByTestId("health-sync-waiting-collibra")).toHaveTextContent(
      "5 differences waiting",
    );
    expect(within(collibra).getByTestId("health-sync-waiting-collibra")).toHaveAttribute(
      "href",
      "/context/sync",
    );
    expect(within(collibra).getByTestId("health-sync-run-collibra")).toHaveTextContent(
      "2 failures",
    );
    // A catalog the review could not read says why, never "no differences".
    const purview = screen.getByTestId("health-sync-purview");
    expect(within(purview).getByTestId("health-sync-failed-purview")).toHaveTextContent(
      "timed out",
    );
    expect(within(purview).queryByTestId("health-sync-waiting-purview")).not.toBeInTheDocument();
    // An ontology source has no catalog differences to read.
    expect(api.fetchReview.mock.calls.map(([id]) => id)).not.toContain("owl");
    expect(screen.getByTestId("health-sync-owl")).toBeInTheDocument();
  });

  it("offers the bulk approval to a curator", async () => {
    render(<ContextHealthPage />);
    expect(await screen.findByTestId("glossary-bulk-approve-btn")).toBeInTheDocument();
  });
});

describe("Context Health's identifier conflicts (REQ-2373)", () => {
  it("lists each vetoed pair with both rows and identifiers to an entity steward", async () => {
    auth.capabilities = ["glossary_read", "table_registration"];
    render(<ContextHealthPage />);
    expect(await count("health-vetoes-total")).toHaveTextContent("3");
    const pair = screen.getByTestId("health-vetoes-pair-0");
    expect(pair).toHaveTextContent("party in registry: different lei");
    expect(pair).toHaveTextContent("Acme Corp (gleif.lei = LEI-1)");
    expect(pair).toHaveTextContent("gleif.lei = LEI-2");
    expect(screen.getByTestId("health-vetoes-hidden")).toHaveTextContent("2 more you cannot read");
  });

  it("is not drawn for a viewer who is no entity steward", async () => {
    api.fetchEntityVetoes.mockClear();
    render(<ContextHealthPage />);
    await count("health-terms-agent-visible");
    expect(screen.queryByTestId("health-vetoes")).not.toBeInTheDocument();
    expect(api.fetchEntityVetoes).not.toHaveBeenCalled();
  });
});

describe("Context Health's oversized blocks (REQ-2374)", () => {
  it("lists each block past its limit with its key, value and size to an entity steward", async () => {
    auth.capabilities = ["glossary_read", "table_registration"];
    render(<ContextHealthPage />);
    expect(await count("health-blocks-total")).toHaveTextContent("2");
    const block = screen.getByTestId("health-blocks-block-0");
    expect(block).toHaveTextContent("party in crm: first_token = john");
    expect(block).toHaveTextContent("1200 rows, limit 1000");
    expect(screen.getByTestId("health-blocks-hidden")).toHaveTextContent("1 more you cannot read");
  });

  it("is not drawn for a viewer who is no entity steward", async () => {
    api.fetchEntityBlocks.mockClear();
    render(<ContextHealthPage />);
    await count("health-terms-agent-visible");
    expect(screen.queryByTestId("health-blocks")).not.toBeInTheDocument();
    expect(api.fetchEntityBlocks).not.toHaveBeenCalled();
    // REQ-2281 (amended 2026-12-24), REQ-2375: nor are crosswalk rows not applied or held merges.
    expect(screen.queryByTestId("health-crosswalk")).not.toBeInTheDocument();
    expect(screen.queryByTestId("health-held")).not.toBeInTheDocument();
  });
});

describe("Context Health's suspicious relationships (REQ-2371)", () => {
  it("lists each finding with its relationships to a holder of table_registration", async () => {
    auth.capabilities = ["glossary_read", "table_registration"];
    render(<ContextHealthPage />);
    expect(await count("health-relationships-total")).toHaveTextContent("3");
    const names = screen.getByTestId("health-relationships-finding-0");
    expect(names).toHaveTextContent(
      "Relationships named REPORTS_TO disagree on kind: hierarchical, related",
    );
    expect(screen.getByTestId("health-relationships-finding-0-team-org")).toHaveTextContent(
      "team-org",
    );
    expect(screen.getByTestId("health-relationships-finding-1")).toHaveTextContent(
      "Cycles in the hierarchy: 1",
    );
    expect(screen.getByTestId("health-relationships-finding-1")).toHaveTextContent("1 → 2 → 3");
    const missing = screen.getByTestId("health-relationships-finding-2");
    expect(missing).toHaveTextContent("Lookup values with no referenced row: 12");
    expect(missing).toHaveTextContent("X1; X2 and 10 more");
    expect(screen.getByTestId("health-relationships-unread")).toHaveTextContent(
      "1 check over data you cannot read was not run",
    );
  });

  it("shows the REQ-2281 consistency counts, each relationship count opening its list", async () => {
    auth.capabilities = ["glossary_read", "table_registration"];
    render(<ContextHealthPage />);
    const total = await count("health-consistency-uncovered-total");
    expect(total).toHaveTextContent("3");
    // Counted at the most specific pair and summed for the broader concept.
    expect(screen.getByTestId("health-consistency-pair-2-4")).toHaveTextContent("Customer – Order");
    expect(screen.getByTestId("health-consistency-pair-2-4-count")).toHaveTextContent("1");
    expect(screen.getByTestId("health-consistency-pair-1-4")).toHaveTextContent(
      "Party – Order, with narrower terms",
    );
    expect(screen.getByTestId("health-consistency-pair-1-4-count")).toHaveTextContent("3");
    // The count opens its list: the ones the viewer reads linked, the rest counted.
    fireEvent.click(screen.getByTestId("health-consistency-pair-1-4-count"));
    expect(await screen.findByTestId("health-consistency-pair-1-4-count-o-s")).toHaveTextContent(
      "o-s",
    );
    expect(screen.getByTestId("health-consistency-pair-1-4-count-hidden")).toHaveTextContent(
      "1 more you cannot read",
    );
    expect(screen.getByTestId("health-consistency-unstated-total")).toHaveTextContent("1");
    expect(screen.getByTestId("health-consistency-unstated-0")).toHaveTextContent(
      "Invoice PART_OF Order",
    );
    expect(screen.getByTestId("health-consistency-no-entity-edges-total")).toHaveTextContent("1");
    expect(screen.getByTestId("health-consistency-no-entity-edges-0")).toHaveTextContent(
      "Invoice RELATED_TO Customer",
    );
    expect(screen.getByTestId("health-consistency-waiting")).toHaveTextContent("2");
    expect(screen.getByTestId("health-consistency-proposed-total")).toHaveTextContent("1");
    expect(screen.getByTestId("health-consistency-proposed-0")).toHaveTextContent(
      "Order RELATED_TO Customer",
    );
    expect(screen.getByTestId("health-consistency-keyed-total")).toHaveTextContent("1");
    expect(screen.getByTestId("health-consistency-keyed")).toHaveTextContent("Ticket");
  });

  it("counts the findings of the latest scheduled run (amended 2026-12-03)", async () => {
    auth.capabilities = ["glossary_read", "table_registration"];
    render(<ContextHealthPage />);
    expect(await count("health-relationships-scheduled")).toHaveTextContent("4");
    expect(screen.getByTestId("health-relationships")).toHaveTextContent(
      "Findings at the scheduled run of",
    );
  });

  it("says when no scheduled run has happened yet", async () => {
    auth.capabilities = ["glossary_read", "table_registration"];
    api.fetchSuspiciousRelationships.mockResolvedValueOnce({
      suspicious: [],
      unread: 0,
      scheduled: null,
    });
    render(<ContextHealthPage />);
    expect(await count("health-relationships-scheduled-none")).toHaveTextContent(
      "The scheduled checks have not run yet",
    );
  });

  it("is not drawn for a viewer without table_registration", async () => {
    api.fetchSuspiciousRelationships.mockClear();
    render(<ContextHealthPage />);
    await count("health-terms-agent-visible");
    expect(screen.queryByTestId("health-relationships")).not.toBeInTheDocument();
    expect(api.fetchSuspiciousRelationships).not.toHaveBeenCalled();
  });
});

describe("Context Health's entities by kind (REQ-2281, amended 2026-12-03)", () => {
  it("counts keyed entities as keyed, apart from the resolved ones", async () => {
    auth.capabilities = ["glossary_read", "table_registration"];
    render(<ContextHealthPage />);
    expect(await count("health-entities-resolved")).toHaveTextContent("1");
    expect(screen.getByTestId("health-entities-keyed")).toHaveTextContent("2");
    expect(screen.getByTestId("health-entities")).toHaveTextContent(
      "Keyed by an authoritative source",
    );
  });

  it("is not drawn for a viewer who is no entity steward", async () => {
    api.fetchEntities.mockClear();
    render(<ContextHealthPage />);
    await count("health-terms-agent-visible");
    expect(screen.queryByTestId("health-entities")).not.toBeInTheDocument();
    expect(api.fetchEntities).not.toHaveBeenCalled();
  });
});

describe("Context Health's entity tables without a key (REQ-2281)", () => {
  it("lists each table whose rows cannot be located to an entity steward", async () => {
    auth.capabilities = ["glossary_read", "table_registration"];
    render(<ContextHealthPage />);
    expect(await count("health-unresolvable-total")).toHaveTextContent("2");
    expect(screen.getByTestId("health-unresolvable-table-0")).toHaveTextContent(
      "party in crm: contacts (full_name) has no key",
    );
    expect(screen.getByTestId("health-unresolvable-hidden")).toHaveTextContent(
      "1 more you cannot read",
    );
  });

  it("is not drawn for a viewer who is no entity steward", async () => {
    api.fetchUnresolvableTables.mockClear();
    render(<ContextHealthPage />);
    await count("health-terms-agent-visible");
    expect(screen.queryByTestId("health-unresolvable")).not.toBeInTheDocument();
    expect(api.fetchUnresolvableTables).not.toHaveBeenCalled();
  });
});

// REQ-2259 (amended 2026-12-04): Context Health has no domain filter of its own; every card counts
// only the navbar's selected domains, and clearing the filter counts everything the role reads.
describe("Context Health under the navbar Domains filter", () => {
  const CARD_READS = [
    "fetchOntologyDrift",
    "fetchClassificationAwaiting",
    "fetchTagsLost",
    "fetchReviewsDue",
    "fetchEntityVetoes",
    "fetchUnresolvableTables",
    "fetchEntityBlocks",
    "fetchCrosswalkRefusals",
    "fetchHeldHubRows",
    "fetchSuspiciousRelationships",
    "fetchRelationshipConsistency",
    "fetchColumnCoverage",
  ] as const;

  beforeEach(() => {
    auth.capabilities = ["glossary_read", "org_settings", "table_registration"];
    api.fetchEntities.mockResolvedValue({
      can_create: true,
      entities: [
        { name: "party", kind: "resolved", domains: ["crm"] },
        { name: "inquiry", kind: "keyed", domains: ["sales"] },
        { name: "order", kind: "keyed", domains: ["sales", "crm"] },
        { name: "place", kind: "resolved", domains: ["*"] },
      ],
    });
    api.fetchSyncing.mockResolvedValue({
      entries: [entry("collibra", { domains: ["sales"] }), entry("purview", { domains: ["crm"] })],
    });
  });

  it("asks every card's read for the selected domains, and counts what is in them", async () => {
    navDomains.set(["crm", "sales"], ["sales"]);
    render(<ContextHealthPage />);
    expect(await count("health-entities-keyed")).toHaveTextContent("2");
    expect(screen.getByTestId("health-entities-resolved")).toHaveTextContent("1");
    expect(await screen.findByTestId("health-sync-collibra")).toBeInTheDocument();
    expect(screen.queryByTestId("health-sync-purview")).not.toBeInTheDocument();
    // Each catalog's differences waiting are only those of the selected domains.
    expect(api.fetchReview).toHaveBeenLastCalledWith("collibra", new Set(["sales"]));
    expect(api.listGlossaryTerms).toHaveBeenLastCalledWith("", true, ["sales"]);
    for (const read of CARD_READS) {
      await waitFor(() => expect(api[read]).toHaveBeenLastCalledWith(new Set(["sales"])));
    }
  });

  it("lists an identity across terms with its terms, and one whose names disagree", async () => {
    // REQ-2281 rule 9, and (amended 2026-12-01) the likely wrong kind.
    const finding = { name: null, kinds: [] };
    api.fetchSuspiciousRelationships.mockResolvedValue({
      suspicious: [
        {
          ...finding,
          check: "identity_across_terms",
          relationships: ["payee-customer"],
          count: 1,
          sample: [["Payee", "Customer"]],
        },
        {
          ...finding,
          check: "identity_names_disagree",
          relationships: ["order-customer"],
          count: 2,
          sample: [["Blue paint", "Globex"]],
        },
        { ...finding, check: "one_side_repeats", relationships: ["o-c"], count: 3, sample: [] },
      ],
      unread: 0,
      scheduled: null,
    });
    render(<ContextHealthPage />);
    const across = await screen.findByTestId("health-relationships-finding-0");
    expect(across).toHaveTextContent("Identity relationship between tables of two different terms");
    expect(across).toHaveTextContent("Payee → Customer");
    const names = screen.getByTestId("health-relationships-finding-1");
    expect(names).toHaveTextContent("Identity relationship whose two ends' names disagree: 2");
    expect(names).toHaveTextContent("Blue paint → Globex");
    const repeats = screen.getByTestId("health-relationships-finding-2"); // REQ-1652
    expect(repeats).toHaveTextContent('more than once on the "one" side of a relationship: 3');
  });

  it("counts the scheduled run's findings in the selected domains, and all once cleared", async () => {
    const scheduledCounts = (total: number) => ({
      ran_at: "2026-12-03T04:00:00Z",
      counts: { lookup_key_repeats: total, one_side_repeats: 0 },
      unread: 0,
    });
    api.fetchSuspiciousRelationships.mockImplementation(async (within) => ({
      suspicious: [],
      unread: 0,
      scheduled: scheduledCounts(within === null ? 5 : 2),
    }));
    navDomains.set(["crm", "sales"], ["sales"]);
    render(<ContextHealthPage />);
    expect(await count("health-relationships-scheduled")).toHaveTextContent("2");
    act(() => navDomains.set(["crm", "sales"], []));
    await waitFor(() =>
      expect(screen.getByTestId("health-relationships-scheduled")).toHaveTextContent("5"),
    );
  });

  it("counts everything the role reads once the filter is cleared", async () => {
    navDomains.set(["crm", "sales"], ["sales"]);
    render(<ContextHealthPage />);
    expect(await count("health-entities-keyed")).toHaveTextContent("2");
    act(() => navDomains.set(["crm", "sales"], []));
    await waitFor(() =>
      expect(screen.getByTestId("health-entities-resolved")).toHaveTextContent("2"),
    );
    expect(await screen.findByTestId("health-sync-purview")).toBeInTheDocument();
    expect(api.fetchReview).toHaveBeenCalledWith("purview", null);
    expect(api.fetchReview).toHaveBeenLastCalledWith(expect.any(String), null);
    await waitFor(() => expect(api.listGlossaryTerms).toHaveBeenLastCalledWith("", true, null));
    for (const read of CARD_READS) {
      await waitFor(() => expect(api[read]).toHaveBeenLastCalledWith(null));
    }
  });
});
