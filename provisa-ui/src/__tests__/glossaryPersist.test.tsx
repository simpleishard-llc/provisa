// Copyright (c) 2026 Kenneth Stott
// Canary: 3f8c2a91-6d4e-4b7a-9c15-e2a07b5d8f43
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// The Ontology page reopens as it was left: the view (list or Ontology View), the search and the
// To review filter are saved in the browser's scoped storage and restored on the next visit. A
// deep link (?term=, ?search=) decides that visit instead, and is not saved over what was left.
// The graph's own menus are saved by graphSettings (graphSettings.test.ts).

import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, fireEvent, within } from "../test-utils/render";
import { GlossaryTab } from "../components/admin/GlossaryTab";
import type { GlossaryTermDetail, ListedGlossaryTerm } from "../api/glossary";

vi.mock("../api/glossary", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api/glossary")>()),
  // REQ-1592: the author/expert picker's roster.
  listAttributablePeople: vi.fn(async () => []),
  listGlossaryTerms: vi.fn(),
  fetchGlossaryTerm: vi.fn(),
  fetchGlossaryFindings: vi.fn(async () => []),
}));

vi.mock("../api/favorites", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api/favorites")>()),
  fetchFavorite: vi.fn(),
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
  selectDomains: vi.fn(),
  domainsEnabled: false,
};
vi.mock("../context/DomainFilterContext", () => ({ useDomainFilter: () => filter }));

// The graph itself is not under test: the Ontology View stands in with the search it is handed,
// and jsdom draws no canvas for the term page's snippet (TermDag.test.tsx).
vi.mock("../components/graph3d/OntologyGraph", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../components/graph3d/OntologyGraph")>()),
  OntologyView: ({ search }: { search: string }) => (
    <div data-testid="ontology-view" data-search={search} />
  ),
  OntologySnippet: () => null,
}));

import { fetchGlossaryTerm, listGlossaryTerms } from "../api/glossary";
import { fetchFavorite, type GraphDiagramState } from "../api/favorites";
import { ONTOLOGY_SETTINGS, savedGraphSettings } from "../pages/tables/profile3d/graphSettings";

const mockList = vi.mocked(listGlossaryTerms);
const mockFetch = vi.mocked(fetchGlossaryTerm);

const LIVE: ListedGlossaryTerm = {
  id: 1,
  name: "Revenue",
  definition: "Money in.",
  calculation_method: null,
  is_abstract: false,
  deprecated: false,
  ref_count: 1,
  table_count: 0,
  identity_gap: false,
  related_to: 0,
  grounded_to: null,
  relationships: 0,
  findings: 0,
  status: "approved",
  status_reason: null,
  status_by: null,
  retire_on: null,
  export_excluded: false,
  retired: false,
  grounding: "grounded",
  agent_visible: true,
  domains: [],
};
// A term with a finding: what To review keeps.
const FLAGGED: ListedGlossaryTerm = { ...LIVE, id: 2, name: "Customer", findings: 1 };

const LIVE_DETAIL: GlossaryTermDetail = {
  command_refs: [],
  ...LIVE,
  refs: [],
  edges_out: [],
  edges_in: [],
  uncovered: [],
  table_relationships: [],
  edges_rejected: [],
  experts: [],
  tags: [],
  pending_on: [],
  grounding_metrics: [],
  curatable: true,
  measured_by: [],
  iri: null,
  entity: null,
  can_make_entity: false,
  definition_generated: false,
};

const search = () =>
  screen.getByTestId("glossary-search").querySelector("input") ??
  (screen.getByTestId("glossary-search") as HTMLInputElement);

const toReviewPill = () =>
  within(screen.getByTestId("glossary-counts-to-review")).getByRole("checkbox");

describe("the Ontology page remembers how it was left", () => {
  beforeEach(() => {
    mockList.mockReset();
    mockList.mockResolvedValue([LIVE, FLAGGED]);
    mockFetch.mockReset();
    mockFetch.mockResolvedValue(LIVE_DETAIL);
    window.localStorage.clear();
  });

  it("reopens in the Ontology View after a reload", async () => {
    const { unmount } = render(<GlossaryTab />);
    await screen.findByTestId("glossary-item-1");
    fireEvent.click(screen.getByTestId("glossary-ontology-toggle"));
    expect(screen.getByTestId("ontology-view")).toBeInTheDocument();
    unmount();

    render(<GlossaryTab />);
    expect(screen.getByTestId("ontology-view")).toBeInTheDocument();
    expect(screen.getByTestId("glossary-ontology-toggle")).toHaveAttribute("aria-pressed", "true");
  });

  it("reopens in the list once the Ontology View is closed", async () => {
    const { unmount } = render(<GlossaryTab />);
    await screen.findByTestId("glossary-item-1");
    fireEvent.click(screen.getByTestId("glossary-ontology-toggle"));
    fireEvent.click(screen.getByTestId("glossary-ontology-toggle"));
    unmount();

    render(<GlossaryTab />);
    expect(await screen.findByTestId("glossary-item-1")).toBeInTheDocument();
    expect(screen.queryByTestId("ontology-view")).not.toBeInTheDocument();
  });

  it("restores the search", async () => {
    const { unmount } = render(<GlossaryTab />);
    await screen.findByTestId("glossary-item-1");
    fireEvent.change(search(), { target: { value: "revenue" } });
    unmount();

    mockList.mockClear();
    render(<GlossaryTab />);
    expect(search()).toHaveValue("revenue");
    await screen.findByTestId("glossary-item-1");
    expect(screen.queryByTestId("glossary-item-2")).not.toBeInTheDocument();
  });

  it("restores To review", async () => {
    const { unmount } = render(<GlossaryTab />);
    await screen.findByTestId("glossary-item-1");
    fireEvent.click(toReviewPill());
    expect(screen.queryByTestId("glossary-item-1")).not.toBeInTheDocument();
    unmount();

    render(<GlossaryTab />);
    await screen.findByTestId("glossary-item-2");
    expect(toReviewPill()).toBeChecked();
    expect(screen.queryByTestId("glossary-item-1")).not.toBeInTheDocument();
  });

  it("a ?term= link opens the list for that visit, and the saved view is kept", async () => {
    const first = render(<GlossaryTab />);
    await screen.findByTestId("glossary-item-1");
    fireEvent.click(screen.getByTestId("glossary-ontology-toggle"));
    first.unmount();

    const linked = render(<GlossaryTab />, { initialEntries: ["/glossary?term=1"] });
    expect(await screen.findByTestId("glossary-item-1")).toBeInTheDocument();
    await screen.findByText("Money in.");
    expect(screen.queryByTestId("ontology-view")).not.toBeInTheDocument();
    linked.unmount();

    render(<GlossaryTab />);
    expect(screen.getByTestId("ontology-view")).toBeInTheDocument();
  });

  it("a ?search= link searches for that visit, and the saved search is kept", async () => {
    const first = render(<GlossaryTab />);
    await screen.findByTestId("glossary-item-1");
    fireEvent.change(search(), { target: { value: "revenue" } });
    first.unmount();

    const linked = render(<GlossaryTab />, { initialEntries: ["/glossary?search=customer"] });
    expect(search()).toHaveValue("customer");
    await screen.findByTestId("glossary-item-2");
    expect(screen.queryByTestId("glossary-item-1")).not.toBeInTheDocument();
    linked.unmount();

    render(<GlossaryTab />);
    expect(search()).toHaveValue("revenue");
  });

  it("a favorite of its graph opens it on the search and settings kept, and stays so (REQ-2425)", async () => {
    const settings = { flat: false, layout: "layered" } as GraphDiagramState["settings"];
    vi.mocked(fetchFavorite).mockResolvedValue({
      id: 9,
      kind: "diagram",
      label: "Money",
      language: null,
      text: null,
      objectId: "ontology",
      createdAt: "2026-12-25T00:00:00Z",
      available: true,
      target: null,
      state: { settings, focus: [], search: "revenue", tickedDomains: ["sales"] },
    });
    const { unmount } = render(<GlossaryTab />, {
      initialEntries: [
        { pathname: "/context/ontology", search: "?favorite=9", state: { favoriteOpened: 1 } },
      ],
    });
    expect(await screen.findByTestId("ontology-view")).toHaveAttribute("data-search", "revenue");
    expect(savedGraphSettings(ONTOLOGY_SETTINGS)).toEqual(settings);
    expect(filter.selectDomains).toHaveBeenCalledWith(["sales"]);
    unmount();

    render(<GlossaryTab />);
    expect(screen.getByTestId("ontology-view")).toHaveAttribute("data-search", "revenue");
  });
});
