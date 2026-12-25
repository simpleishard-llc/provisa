// Copyright (c) 2026 Kenneth Stott
// Canary: 6a2e9f74-1d5b-4c9a-8e3f-2b7d4a1c9e60
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1387, REQ-2144: a term's status (set by people) and its grounding (computed) are shown as
// separate chips and filtered apart, client-side: both are already in every ListedGlossaryTerm
// the list fetch returns.

import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, fireEvent, within } from "../test-utils/render";
import { GlossaryTab } from "../components/admin/GlossaryTab";
import type { ListedGlossaryTerm } from "../api/glossary";

// jsdom draws no canvas: the term page's ontology snippet is tested on its own (TermDag.test.tsx).
vi.mock("../components/graph3d/OntologyGraph", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../components/graph3d/OntologyGraph")>()),
  OntologySnippet: () => null,
}));
vi.mock("../api/glossary", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api/glossary")>()),
  // REQ-1592: the author/expert picker's roster.
  listAttributablePeople: vi.fn(async () => []),
  listGlossaryTerms: vi.fn(),
  // The detail is not under test here: a term opened stays being read.
  fetchGlossaryTerm: vi.fn(() => new Promise(() => {})),
  // A term with no findings: the findings list names none.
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

import { listGlossaryTerms } from "../api/glossary";
import { storageKey as scopedKey } from "../lib/browserStorage";

const mockList = vi.mocked(listGlossaryTerms);

const APPROVED: ListedGlossaryTerm = {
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
// A draft a steward has not approved, reaching data only through terms not yet approved.
const DRAFT: ListedGlossaryTerm = {
  ...APPROVED,
  grounding: "grounded_pending",
  agent_visible: false,
  id: 2,
  name: "Churn Velocity",
  ref_count: 0,
  table_count: 0,
  identity_gap: false,
  related_to: 0,
  findings: 0,
  status: "draft",
  status_reason: null,
  status_by: null,
  retire_on: null,
};
// Retired: out of service, so it reaches no data.
const RETIRED: ListedGlossaryTerm = {
  ...APPROVED,
  grounding: "not_grounded",
  agent_visible: false,
  id: 3,
  name: "Legacy Metric",
  retired: true,
  status: "retired",
};

describe("glossary status and grounding filters", () => {
  beforeEach(() => {
    mockList.mockReset();
    mockList.mockResolvedValue([APPROVED, DRAFT, RETIRED]);
    window.localStorage.clear();
  });

  const statusPill = (name: RegExp) =>
    within(screen.getByTestId("glossary-counts")).getByRole("checkbox", { name });

  const pick = async (filter: string, option: string) => {
    fireEvent.click(screen.getByTestId(filter));
    fireEvent.click(await screen.findByRole("option", { name: option, hidden: true }));
  };

  it("shows every term by default", async () => {
    render(<GlossaryTab />);
    await screen.findByTestId("glossary-item-1");
    expect(screen.getByTestId("glossary-item-2")).toBeInTheDocument();
    expect(screen.getByTestId("glossary-item-3")).toBeInTheDocument();
    expect(statusPill(/All/)).toBeChecked();
    // REQ-2277 (amended 2026-12-24): a status is chosen by its pill and nowhere else.
    expect(screen.queryByTestId("glossary-status-filter")).toBeNull();
    expect(screen.getByTestId("glossary-grounding-filter")).toHaveValue("");
  });

  it("says status and grounding in columns of their own", async () => {
    render(<GlossaryTab />);
    await screen.findByTestId("glossary-item-1");
    // REQ-2277 (amended 2026-12-23): with no term open each is a column, said of every term.
    expect(screen.getByTestId("glossary-status-1")).toHaveTextContent("Approved");
    expect(screen.getByTestId("glossary-status-2")).toHaveTextContent("Draft");
    expect(screen.getByTestId("glossary-grounded-to-2")).toHaveTextContent(
      "Grounded · via a draft",
    );
    expect(screen.getByTestId("glossary-grounded-to-3")).toHaveTextContent("Not grounded");
    expect(screen.queryByTestId("glossary-grounding-2")).toBeNull();
  });

  // Beside an open term the list is its names and icons.
  const openTerm = async (id: number) => {
    fireEvent.click(await screen.findByTestId(`glossary-item-${id}`));
    await screen.findByTestId("glossary-detail");
  };

  it("marks status and grounding as separate chips beside an open term", async () => {
    render(<GlossaryTab />);
    await openTerm(1);
    // An approved term is the ordinary case: the list marks only its grounding.
    expect(screen.queryByTestId("glossary-status-1")).toBeNull();
    // A Property (bound to a column) is always grounded: no ground symbol on its row.
    expect(screen.queryByTestId("glossary-grounding-1")).toBeNull();
    // REQ-1387 (amended 2026-12-07, COVERAGE STATES): a draft row carries no Draft badge.
    expect(screen.queryByTestId("glossary-status-2")).toBeNull();
    // Pending: the same symbol, muted, saying its path awaits approval.
    const pending = screen.getByTestId("glossary-grounding-2");
    expect(pending).toHaveAttribute("data-grounding", "grounded_pending");
    const pendingIcon = within(pending).getByRole("img");
    expect(pendingIcon).toHaveAttribute("data-ground-state", "grounded_pending");
    expect(pendingIcon).toHaveAttribute(
      "aria-label",
      "Reaches data, but only through terms not yet approved",
    );
    // Not grounded: no chip.
    expect(screen.queryByTestId("glossary-grounding-3")).toBeNull();
  });

  it("shows the ground symbol on Concepts only", async () => {
    const CLASS: ListedGlossaryTerm = {
      ...APPROVED,
      id: 4,
      name: "Customer",
      ref_count: 0,
      table_count: 1,
    };
    const CONCEPT: ListedGlossaryTerm = {
      ...APPROVED,
      id: 5,
      name: "Loyalty",
      ref_count: 0,
      table_count: 0,
    };
    mockList.mockResolvedValue([APPROVED, CLASS, CONCEPT, DRAFT, RETIRED]);
    render(<GlossaryTab />);
    await openTerm(5);
    expect(screen.getByTestId("glossary-role-1")).toHaveAttribute("data-role", "property");
    expect(screen.getByTestId("glossary-role-4")).toHaveAttribute("data-role", "class");
    expect(screen.queryByTestId("glossary-grounding-1")).toBeNull();
    expect(screen.queryByTestId("glossary-grounding-4")).toBeNull();
    // A Concept grounded through relationships: the green symbol.
    const grounded = screen.getByTestId("glossary-grounding-5");
    expect(grounded).toHaveAttribute("data-grounding", "grounded");
    expect(within(grounded).getByRole("img")).toHaveAttribute("data-ground-state", "grounded");
    // Pending through a draft term: muted.
    expect(within(screen.getByTestId("glossary-grounding-2")).getByRole("img")).toHaveAttribute(
      "data-ground-state",
      "grounded_pending",
    );
    // Not grounded: none.
    expect(screen.queryByTestId("glossary-grounding-3")).toBeNull();
  });

  it("narrows the list by status, client-side", async () => {
    render(<GlossaryTab />);
    await screen.findByTestId("glossary-item-1");
    const callsBefore = mockList.mock.calls.length;
    fireEvent.click(statusPill(/Draft/));
    expect(screen.queryByTestId("glossary-item-1")).not.toBeInTheDocument();
    expect(screen.getByTestId("glossary-item-2")).toBeInTheDocument();
    expect(screen.queryByTestId("glossary-item-3")).not.toBeInTheDocument();
    expect(mockList.mock.calls.length).toBe(callsBefore);
  });

  it("clears the status when its pill is clicked again", async () => {
    render(<GlossaryTab />);
    await screen.findByTestId("glossary-item-1");
    fireEvent.click(statusPill(/Draft/));
    expect(screen.queryByTestId("glossary-item-1")).not.toBeInTheDocument();
    fireEvent.click(statusPill(/Draft/));
    expect(await screen.findByTestId("glossary-item-1")).toBeInTheDocument();
    expect(screen.getByTestId("glossary-item-3")).toBeInTheDocument();
  });

  it("narrows the list by grounding, in the words findings use", async () => {
    render(<GlossaryTab />);
    await screen.findByTestId("glossary-item-1");
    await pick("glossary-grounding-filter", "Grounded · via a draft");
    const list = screen.getByTestId("glossary-list");
    expect(within(list).queryByTestId("glossary-item-1")).not.toBeInTheDocument();
    expect(within(list).getByTestId("glossary-item-2")).toBeInTheDocument();
    await pick("glossary-grounding-filter", "Not grounded");
    expect(within(list).getByTestId("glossary-item-3")).toBeInTheDocument();
    expect(within(list).queryByTestId("glossary-item-2")).not.toBeInTheDocument();
  });

  it("remembers the choice in localStorage and restores it", async () => {
    const { unmount } = render(<GlossaryTab />);
    await screen.findByTestId("glossary-item-1");
    fireEvent.click(statusPill(/Approved/));
    expect(window.localStorage.getItem(scopedKey("glossary.status"))).toBe("approved");
    unmount();

    render(<GlossaryTab />);
    await screen.findByTestId("glossary-item-1");
    expect(statusPill(/Approved/)).toBeChecked();
    expect(screen.queryByTestId("glossary-item-2")).not.toBeInTheDocument();
  });

  // REQ-2277 (amended 2026-12-20): the status strip counts each status and is where one is chosen.
  it("counts every term and each status, under the other filters", async () => {
    render(<GlossaryTab />);
    await screen.findByTestId("glossary-item-1");
    const strip = screen.getByTestId("glossary-counts");
    expect(within(strip).getByTestId("glossary-counts-total")).toHaveTextContent("All3");
    expect(within(strip).getByTestId("glossary-counts-draft")).toHaveTextContent("Draft1");
    expect(within(strip).getByTestId("glossary-counts-approved")).toHaveTextContent("Approved1");
    // A status no term has shows no pill (REQ-2277, amended 2026-12-20).
    expect(within(strip).queryByTestId("glossary-counts-deprecated")).not.toBeInTheDocument();
    expect(within(strip).getByTestId("glossary-counts-retired")).toHaveTextContent("Retired1");
    await pick("glossary-grounding-filter", "Not grounded");
    expect(within(strip).getByTestId("glossary-counts-total")).toHaveTextContent("All1");
  });

  it("narrows the list to a status chip, and All shows every term again", async () => {
    render(<GlossaryTab />);
    await screen.findByTestId("glossary-item-1");
    const strip = screen.getByTestId("glossary-counts");
    fireEvent.click(within(strip).getByRole("checkbox", { name: /Draft/ }));
    expect(screen.queryByTestId("glossary-item-1")).not.toBeInTheDocument();
    expect(screen.getByTestId("glossary-item-2")).toBeInTheDocument();
    expect(window.localStorage.getItem(scopedKey("glossary.status"))).toBe("draft");
    fireEvent.click(within(strip).getByRole("checkbox", { name: /All/ }));
    expect(await screen.findByTestId("glossary-item-1")).toBeInTheDocument();
    expect(screen.getByTestId("glossary-item-3")).toBeInTheDocument();
  });

  // Several statuses are no longer chosen here, but a link or a choice kept from before may name them.
  it.each(["kept", "linked"])("opens several statuses %s, each pill checked", async (from) => {
    if (from === "kept")
      window.localStorage.setItem(scopedKey("glossary.status"), "approved,retired");
    render(<GlossaryTab />, {
      initialEntries: [
        from === "kept"
          ? "/context/ontology"
          : "/context/ontology?panel=terms&status=approved,retired",
      ],
    });
    await screen.findByTestId("glossary-item-1");
    expect(screen.getByTestId("glossary-item-3")).toBeInTheDocument();
    expect(screen.queryByTestId("glossary-item-2")).not.toBeInTheDocument();
    expect(statusPill(/Approved/)).toBeChecked();
    expect(statusPill(/Retired/)).toBeChecked();
    expect(statusPill(/All/)).not.toBeChecked();
    fireEvent.click(statusPill(/Draft/));
    expect(screen.getByTestId("glossary-item-2")).toBeInTheDocument();
    expect(screen.queryByTestId("glossary-item-1")).not.toBeInTheDocument();
  });

  it("switches To review by its own pill, beside the status chosen", async () => {
    mockList.mockResolvedValue([{ ...APPROVED, findings: 1 }, { ...DRAFT, findings: 2 }, RETIRED]);
    render(<GlossaryTab />);
    await screen.findByTestId("glossary-item-1");
    const pill = () => screen.queryByTestId("glossary-counts-to-review");
    expect(pill()).toHaveTextContent("To review2");
    fireEvent.click(statusPill(/To review/));
    expect(screen.queryByTestId("glossary-item-3")).not.toBeInTheDocument();
    fireEvent.click(statusPill(/Draft/));
    expect(pill()).toHaveTextContent("To review1");
    expect(statusPill(/To review/)).toBeChecked();
    expect(screen.queryByTestId("glossary-item-1")).not.toBeInTheDocument();
    expect(screen.getByTestId("glossary-item-2")).toBeInTheDocument();
    fireEvent.click(statusPill(/To review/));
    expect(statusPill(/Draft/)).toBeChecked();
    // No retired term is to be reviewed: no pill.
    fireEvent.click(statusPill(/Retired/));
    expect(pill()).toBeNull();
  });

  it("keeps no choice for the removed Deprecated checkbox", async () => {
    window.localStorage.setItem(scopedKey("glossary.showDeprecated"), "false");
    render(<GlossaryTab />);
    await screen.findByTestId("glossary-item-1");
    expect(mockList).toHaveBeenCalledWith("", true, null);
    expect(screen.queryByTestId("glossary-show-deprecated")).toBeNull();
  });
});
