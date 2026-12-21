// Copyright (c) 2026 Kenneth Stott
// Canary: 5a9c1e08-3b74-4d62-8f09-2e6d7a0c4b95
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1160/REQ-1161: lineage explorer page — build a statement graph, render cycles characterization.

import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, fireEvent, waitFor } from "../test-utils/render";
import type { LineageGraphData } from "../api/lineage";
import { readCollapsibleStates } from "../components/collapsible/collapsibleState";

const graph: LineageGraphData = {
  nodes: [
    {
      id: "orders.amount",
      column: "amount",
      relation: "orders",
      kind: "source",
      materialized: false,
    },
    { id: "total", column: "total", relation: null, kind: "derived", materialized: false },
  ],
  edges: [
    {
      source: "orders.amount",
      target: "total",
      transform: "orders.amount",
      ops: [{ name: "amount", kind: "identity" }],
    },
  ],
  outputs: ["total"],
  cycles: [{ nodes: ["x.c", "y.c"], has_materialization_boundary: false, classification: "error" }],
};

const fetchLineageGraph = vi.fn(async (..._a: unknown[]) => graph);
const fetchFederationGraph = vi.fn(async (..._a: unknown[]) => graph);

vi.mock("../api/lineage", () => ({
  fetchLineageGraph: (...a: unknown[]) => fetchLineageGraph(...a),
  fetchFederationGraph: (...a: unknown[]) => fetchFederationGraph(...a),
}));

const auth = {
  selectedRoles: [{ id: "analyst" }],
  activeOrgId: "acme",
  capabilities: ["view_governance"],
  demonstrated: [],
  loading: false,
};
vi.mock("../context/AuthContext", () => ({ useAuth: () => auth }));

// The lineage role picker lists EVERY role in the org, not only the ones the user holds (REQ-1628).
const fetchOrgRoles = vi.fn(async (_orgId: string) => [
  { id: "analyst", capabilities: [], demonstrated: [], domain_access: ["*"] },
  { id: "auditor", capabilities: [], demonstrated: [], domain_access: ["*"] },
  { id: "vet", capabilities: [], demonstrated: [], domain_access: ["*"] },
]);
// The org id is forwarded, not swallowed: which org's roles are fetched is part of what this
// suite asserts, and a zero-arg wrapper would make that assertion unfalsifiable.
vi.mock("../api/admin", () => ({ fetchOrgRoles: (orgId: string) => fetchOrgRoles(orgId) }));

// Stub the cytoscape-backed DAG (cytoscape needs a real layout engine, unavailable in jsdom).
// The stub surfaces the collapse/expand and modal callbacks as buttons so the page's REQ-1627
// wiring is testable without a layout engine.
vi.mock("../components/lineage/LineageDag", () => ({
  LineageDag: (props: {
    collapsedRelations?: ReadonlySet<string>;
    onCollapseAll?: () => void;
    onExpandAll?: () => void;
    onOpenModal?: () => void;
  }) => (
    <div data-testid="lineage-dag-stub">
      <span data-testid="collapsed-list">{[...(props.collapsedRelations ?? [])].join(",")}</span>
      {props.onCollapseAll && (
        <button data-testid="stub-collapse-all" onClick={props.onCollapseAll} />
      )}
      {props.onExpandAll && <button data-testid="stub-expand-all" onClick={props.onExpandAll} />}
      {props.onOpenModal && <button data-testid="stub-open-modal" onClick={props.onOpenModal} />}
    </div>
  ),
}));

import { LineagePage } from "../pages/LineagePage";
import { LINEAGE_DEMO_SQL } from "../tour/tourSteps";
import { LINEAGE_ROLE_PILLS_MAX_HEIGHT } from "../pages/lineageLayout";

// The page is mounted at its own route: its title reads the page help from it (REQ-2277 rule 8).
const LINEAGE = ["/lineage"];

describe("LineagePage — REQ-1160/1161", () => {
  beforeEach(() => {
    fetchLineageGraph.mockClear();
    fetchFederationGraph.mockClear();
    sessionStorage.clear();
  });

  it("gives the query and button panels a proportional share with a floor each, wrapping below both", () => {
    // jsdom does no layout: this proves the style contract, not how the page looks when narrow.
    render(<LineagePage />, { initialEntries: LINEAGE });
    const editor = screen.getByTestId("lineage-editor-panel");
    const controls = screen.getByTestId("lineage-controls-panel");
    expect(editor.style.flexGrow).toBe("3");
    expect(editor.style.flexShrink).toBe("1");
    expect(editor.style.minWidth).toBe("20rem");
    expect(controls.style.flexGrow).toBe("1");
    expect(controls.style.flexShrink).toBe("1");
    expect(controls.style.minWidth).toBe("14rem");
    expect(editor.parentElement?.style.getPropertyValue("--group-wrap")).toBe("wrap");
  });

  it("builds a statement graph and renders the DAG", async () => {
    render(<LineagePage />, { initialEntries: LINEAGE });
    fireEvent.click(screen.getByTestId("lineage-build"));
    await waitFor(() => expect(fetchLineageGraph).toHaveBeenCalled());
    expect(await screen.findByTestId("lineage-dag-stub")).toBeInTheDocument();
  });

  // REQ-2277 rule 15: the work-surface header carries the trace as its primary action and says
  // what the surface shows in its status chip.
  it("heads the page with the work-surface header: the trace at the right, its state as a chip", async () => {
    render(<LineagePage />, { initialEntries: LINEAGE });
    const header = screen.getByTestId("work-surface-header");
    // The same head as every page: its icon, its name and the (?) help (PageTitle), no breadcrumb.
    expect(header).toContainElement(screen.getByTestId("page-title"));
    expect(screen.getByRole("heading", { level: 2, name: "Data Lineage" })).toBeTruthy();
    expect(screen.queryByRole("navigation", { name: "Breadcrumb" })).toBeNull();
    expect(header).toContainElement(screen.getByTestId("lineage-build"));
    expect(screen.getByTestId("work-surface-status")).toHaveTextContent("Not analyzed");
    fireEvent.click(screen.getByTestId("lineage-build"));
    await screen.findByTestId("lineage-dag-stub");
    expect(screen.getByTestId("work-surface-status")).toHaveTextContent("Statement Lineage");
  });

  it("characterizes a boundary-less cycle as an error", async () => {
    render(<LineagePage />, { initialEntries: LINEAGE });
    fireEvent.click(screen.getByTestId("lineage-build"));
    expect(await screen.findByText(/no materialization boundary/i)).toBeInTheDocument();
    expect(screen.getByText("error")).toBeInTheDocument();
  });

  it("loads the federation graph on demand, through the picked role", async () => {
    render(<LineagePage />, { initialEntries: LINEAGE });
    fireEvent.click(screen.getByTestId("lineage-federation"));
    // REQ-1625: the role is the analytic lens, so it travels with the request. It opens on the
    // user's own role and is changed with the page's own picker.
    await waitFor(() =>
      expect(fetchFederationGraph).toHaveBeenCalledWith(
        expect.objectContaining({ roles: ["analyst"] }),
      ),
    );
  });

  it("offers every role in the org as a lineage perspective, not only the held ones", async () => {
    render(<LineagePage />, { initialEntries: LINEAGE });
    await waitFor(() => expect(fetchOrgRoles).toHaveBeenCalledWith("acme"));
    fireEvent.click(screen.getByTestId("lineage-roles"));
    // REQ-1628: "vet" is a role the user does not hold; analysing its lineage is the point.
    expect(await screen.findByText("vet")).toBeInTheDocument();
  });

  it("withholds the perspective controls from a caller without view_governance", async () => {
    auth.capabilities = [];
    try {
      render(<LineagePage />, { initialEntries: LINEAGE });
      expect(screen.queryByTestId("lineage-roles")).not.toBeInTheDocument();
      expect(screen.queryByTestId("lineage-federation")).not.toBeInTheDocument();
    } finally {
      auth.capabilities = ["view_governance"];
    }
  });

  it("collapses every relation when the federation loads, and expands on demand", async () => {
    render(<LineagePage />, { initialEntries: LINEAGE });
    fireEvent.click(screen.getByTestId("lineage-federation"));
    // REQ-1627: a federation arrives collapsed — one node per relation, not one per column.
    expect(await screen.findByText("orders")).toBeInTheDocument();
    fireEvent.click(screen.getByTestId("stub-expand-all"));
    await waitFor(() => expect(screen.getByTestId("collapsed-list")).toHaveTextContent(""));
    fireEvent.click(screen.getByTestId("stub-collapse-all"));
    await waitFor(() => expect(screen.getByTestId("collapsed-list")).toHaveTextContent("orders"));
  });

  it("opens the near-fullscreen view over the same graph", async () => {
    render(<LineagePage />, { initialEntries: LINEAGE });
    fireEvent.click(screen.getByTestId("lineage-build"));
    await screen.findByTestId("lineage-dag-stub");
    expect(screen.getAllByTestId("lineage-dag-stub")).toHaveLength(1);
    fireEvent.click(screen.getByTestId("stub-open-modal"));
    // REQ-1627: the modal hosts a second view of the same graph.
    await waitFor(() => expect(screen.getAllByTestId("lineage-dag-stub")).toHaveLength(2));
  });

  // REQ-1161 (amended 2026-12-20): the page opens with a statement that traces in the default demo.
  it("opens with the product tour's traced statement, which the build sends", async () => {
    render(<LineagePage />, { initialEntries: LINEAGE });
    fireEvent.click(screen.getByTestId("lineage-build"));
    await waitFor(() => expect(fetchLineageGraph).toHaveBeenCalled());
    expect(fetchLineageGraph.mock.calls[0][0]).toBe(LINEAGE_DEMO_SQL);
    expect(LINEAGE_DEMO_SQL).toContain('"pet_store"."inquiries"');
  });

  // REQ-1161 (amended 2026-12-20): a refused statement shows why and no graph -- never an empty box.
  it("shows the refusal and no graph when Statement Lineage refuses the statement", async () => {
    const refusal =
      "Statement Lineage cannot trace this statement: the model holds no relation orders";
    fetchLineageGraph.mockRejectedValueOnce(new Error(refusal));
    render(<LineagePage />, { initialEntries: LINEAGE });
    fireEvent.click(screen.getByTestId("lineage-build"));
    expect(await screen.findByTestId("lineage-error")).toHaveTextContent(refusal);
    expect(screen.queryByTestId("lineage-dag-stub")).toBeNull();
    expect(screen.queryByTestId("lineage-empty")).toBeNull();
  });

  it("auto-builds from a ?sql= deep link (the show-lineage entry point)", async () => {
    render(<LineagePage />, { initialEntries: ["/lineage?sql=SELECT%20a%20FROM%20t"] });
    await waitFor(() => expect(fetchLineageGraph).toHaveBeenCalledWith("SELECT a FROM t"));
    expect(await screen.findByTestId("lineage-dag-stub")).toBeInTheDocument();
  });

  // REQ-2277 (maintainer 2026-12-20): the intro is an expandable panel, closed until opened, and it
  // opens again as this viewer left it.
  it("folds the intro into a collapsible panel, closed by default and remembered when opened", () => {
    localStorage.clear();
    const { unmount } = render(<LineagePage />, { initialEntries: LINEAGE });
    const toggle = screen.getByTestId("lineage-intro-toggle");
    expect(toggle).toHaveTextContent("How lineage works");
    expect(toggle).toHaveAttribute("aria-expanded", "false");
    expect(screen.getByTestId("lineage-intro")).toHaveAttribute("data-collapsible-id", "lineage.intro");
    fireEvent.click(toggle);
    expect(toggle).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByText(/maps each result column back/)).toBeInTheDocument();
    expect(readCollapsibleStates()["lineage.intro"]).toEqual({ intro: true });
    unmount();
    render(<LineagePage />, { initialEntries: LINEAGE });
    expect(screen.getByTestId("lineage-intro-toggle")).toHaveAttribute("aria-expanded", "true");
    localStorage.clear();
  });

  // REQ-2277 (maintainer 2026-12-20): Complete Lineage is a page action, in the head beside the
  // statement trace, not a button under the role picker.
  it("puts Complete Lineage in the head's action bar beside Statement Lineage", () => {
    render(<LineagePage />, { initialEntries: LINEAGE });
    const actions = screen.getByTestId("work-surface-action");
    expect(actions).toContainElement(screen.getByTestId("lineage-federation"));
    expect(actions).toContainElement(screen.getByTestId("lineage-build"));
    expect(screen.getByTestId("lineage-controls-panel")).not.toContainElement(
      screen.getByTestId("lineage-federation"),
    );
  });

  // REQ-2277 (maintainer 2026-12-20): with every role picked, the picker shows at most three lines
  // of role pills and scrolls inside beyond that; the open list is unchanged.
  it("bounds the role picker's pills to three lines, scrolling inside beyond that", () => {
    render(<LineagePage />, { initialEntries: LINEAGE });
    const pills = screen
      .getByTestId("lineage-roles")
      .closest(".mantine-MultiSelect-pillsList") as HTMLElement | null;
    expect(pills).not.toBeNull();
    expect(pills?.style.maxHeight).toBe(LINEAGE_ROLE_PILLS_MAX_HEIGHT);
    expect(pills?.style.overflowY).toBe("auto");
  });

  it("auto-loads the federation graph focused from a ?focus= deep link", async () => {
    render(<LineagePage />, { initialEntries: ["/lineage?focus=mv_daily.total"] });
    await waitFor(() =>
      expect(fetchFederationGraph).toHaveBeenCalledWith({ focus: "mv_daily.total" }),
    );
  });
});
