// Copyright (c) 2026 Kenneth Stott
// Canary: 6677f29f-be8e-40c7-bdcd-87fe59186c05
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// Everything a reader sets on the Ontology graph is there again after a reload: each option is
// changed through its control, the graph is unmounted and mounted afresh, and the control and the
// scene read as they were left. Nothing saved, a graph opens Force, whatever its edges fit.

import { afterEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor, within } from "../../../test-utils/render";
import { getStored, setStored } from "../../../lib/browserStorage";
import { TourRunningContext } from "../../../tour/tourRunning";
import { TERM_GRAPH_DEPTH, termPreset } from "../ontologyPresets";

type Calls = Record<string, ReturnType<typeof vi.fn>>;
const made = vi.hoisted(() => ({ scenes: [] as Calls[] }));
vi.mock("../graphScene", () => ({
  GraphScene: class {
    constructor() {
      const calls: Calls = {};
      for (const m of [
        "setTheme",
        "setRotate",
        "setGrid",
        "dispose",
        "resetView",
        "setHover",
        "setData",
        "setSelected",
        "focus",
        "setFlat",
        "setArcs",
        "watchView",
        "readerView",
        "showView",
      ])
        calls[m] = vi.fn();
      Object.assign(this, calls);
      made.scenes.push(calls);
    }
  },
}));
// A 2D graph is drawn by cytoscape, which jsdom cannot draw; what matters here is that it is chosen.
vi.mock("../LaneStage", () => ({ LaneStage: () => <div data-testid="x-lanes" /> }));

import { GraphExplorer } from "../GraphExplorer";
import { ONTOLOGY_SCOPE, type GraphData } from "../graphModel";

// One rank class, no cycle: the shape the opening layout used to open Layered.
const DATA: GraphData = {
  nodes: [
    { id: "term:1", type: "term", label: "Customer", domains: ["sales"], status: "approved" },
    { id: "term:2", type: "term", label: "Supplier", domains: ["procurement"], status: "draft" },
    { id: "term:3", type: "term", label: "Invoice", domains: ["finance"], status: "approved" },
    { id: "d:sales", type: "domain", label: "sales" },
    { id: "c:1", type: "column", label: "id" },
  ],
  edges: [
    { id: "e1", a: "term:2", b: "term:1", kind: "term_edge", label: "KIND_OF" },
    { id: "e2", a: "term:3", b: "term:1", kind: "term_edge", label: "PART_OF" },
    { id: "e3", a: "term:1", b: "d:sales", kind: "in_domain" },
    { id: "e4", a: "term:1", b: "c:1", kind: "term_binding" },
  ],
};

const explorer = () => (
  <GraphExplorer
    data={DATA}
    scope={ONTOLOGY_SCOPE}
    preset="ontology"
    depth={2}
    settingsKey={{ kind: "ontology", subject: null }}
    exportName="ontology"
    testId="x"
  />
);

/** The last scene made, once the graph has one and has drawn. */
async function scene(): Promise<Calls> {
  await waitFor(() => expect(made.scenes.length).toBeGreaterThan(0));
  const s = made.scenes[made.scenes.length - 1];
  await waitFor(() => expect(s.setData).toHaveBeenCalled());
  return s;
}

/** Leave the page and come back: a remount reads only what was saved. */
function reload(view: ReturnType<typeof render>) {
  view.unmount();
  made.scenes.length = 0;
  return render(explorer());
}

async function pick(menu: string, value: string) {
  fireEvent.click(screen.getByTestId(menu));
  fireEvent.click(await screen.findByTestId(`${menu}-option-${value}`));
  fireEvent.click(screen.getByTestId(menu));
}

afterEach(() => {
  made.scenes.length = 0;
});

describe("the layout a graph opens in", () => {
  it("is Force with nothing saved, where Layered would fit", async () => {
    render(explorer());
    const s = await scene();
    expect(screen.getByRole("radio", { name: "Force" })).toBeChecked();
    expect(screen.getByRole("radio", { name: "Layered" })).not.toBeDisabled();
    expect(s.setArcs).toHaveBeenLastCalledWith(false);
  });

  it("is a saved Layered, still", async () => {
    setStored("graph3d.ontology.org", JSON.stringify({ layout: "layered" }));
    render(explorer());
    const s = await scene();
    expect(screen.getByRole("radio", { name: "Layered" })).toBeChecked();
    await waitFor(() => expect(s.setArcs).toHaveBeenLastCalledWith(true));
  });

  it("is the Taxonomy preset's own Layered, until the reader chooses Force, and that is kept", async () => {
    const view = render(explorer());
    await scene();
    fireEvent.click(screen.getByRole("radio", { name: "Taxonomy" }));
    await waitFor(() => expect(screen.getByRole("radio", { name: "Layered" })).toBeChecked());
    fireEvent.click(screen.getByRole("radio", { name: "Force" }));
    reload(view);
    await scene();
    expect(screen.getByRole("radio", { name: "Taxonomy" })).toBeChecked();
    expect(screen.getByRole("radio", { name: "Force" })).toBeChecked();
  });
});

describe("what the reader sets on the graph, after a reload", () => {
  it("keeps Layered", async () => {
    const view = render(explorer());
    await scene();
    fireEvent.click(screen.getByRole("radio", { name: "Layered" }));
    reload(view);
    const s = await scene();
    expect(screen.getByRole("radio", { name: "Layered" })).toBeChecked();
    await waitFor(() => expect(s.setArcs).toHaveBeenLastCalledWith(true));
  });

  it("keeps Force over a preset that opens Layered", async () => {
    setStored("graph3d.ontology.org", JSON.stringify({ preset: "taxonomy", layout: "force" }));
    render(explorer());
    await scene();
    expect(screen.getByRole("radio", { name: "Force" })).toBeChecked();
  });

  it("keeps the preset", async () => {
    const view = render(explorer());
    await scene();
    fireEvent.click(screen.getByRole("radio", { name: "Taxonomy" }));
    reload(view);
    await scene();
    expect(screen.getByRole("radio", { name: "Taxonomy" })).toBeChecked();
  });

  it("keeps 2D, and 3D's choices underneath it", async () => {
    const view = render(explorer());
    await scene();
    fireEvent.click(screen.getByRole("radio", { name: "Layered" }));
    fireEvent.click(screen.getByRole("radio", { name: "2D" }));
    expect(await screen.findByTestId("x-lanes")).toBeInTheDocument();
    const again = reload(view);
    expect(await screen.findByTestId("x-lanes")).toBeInTheDocument();
    expect(screen.getByRole("radio", { name: "2D" })).toBeChecked();
    fireEvent.click(screen.getByRole("radio", { name: "3D" }));
    await scene();
    expect(screen.getByRole("radio", { name: "Layered" })).toBeChecked();
    reload(again);
    await scene();
    expect(screen.getByRole("radio", { name: "3D" })).toBeChecked();
  });

  it("keeps Rotate", async () => {
    const view = render(explorer());
    await scene();
    fireEvent.click(screen.getByRole("button", { name: "Rotate", hidden: true }));
    reload(view);
    const s = await scene();
    expect(screen.getByRole("button", { name: "Rotate", hidden: true })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    await waitFor(() => expect(s.setRotate).toHaveBeenLastCalledWith(true));
  });

  it("keeps Grid on, then off again", async () => {
    const first = render(explorer());
    await scene();
    const grid = () => screen.getByRole("button", { name: "Grid", hidden: true });
    expect(grid()).toHaveAttribute("aria-pressed", "false");
    fireEvent.click(grid());
    const second = reload(first);
    const s = await scene();
    expect(grid()).toHaveAttribute("aria-pressed", "true");
    await waitFor(() => expect(s.setGrid).toHaveBeenLastCalledWith(true));
    fireEvent.click(grid());
    reload(second);
    const t = await scene();
    expect(grid()).toHaveAttribute("aria-pressed", "false");
    await waitFor(() => expect(t.setGrid).toHaveBeenLastCalledWith(false));
  });

  it("keeps the tightness slider", async () => {
    const view = render(explorer());
    await scene();
    const before = Number(screen.getByRole("slider").getAttribute("aria-valuenow"));
    fireEvent.keyDown(screen.getByRole("slider"), { key: "ArrowRight" });
    const set = Number(screen.getByRole("slider").getAttribute("aria-valuenow"));
    expect(set).toBeGreaterThan(before);
    reload(view);
    await scene();
    expect(Number(screen.getByRole("slider").getAttribute("aria-valuenow"))).toBe(set);
  });

  it("keeps the Layers chosen", async () => {
    const view = render(explorer());
    await scene();
    await pick("x-layers-menu", "domains");
    const said = screen.getByTestId("x-layers-menu").textContent;
    reload(view);
    await scene();
    expect(screen.getByTestId("x-layers-menu").textContent).toBe(said);
    expect(said).not.toContain("Domains");
  });

  it("keeps the Terms chosen, by status and Unconnected", async () => {
    const view = render(explorer());
    await scene();
    await pick("x-terms-menu", "draft");
    await pick("x-terms-menu", "unconnected");
    const said = screen.getByTestId("x-terms-menu").textContent;
    reload(view);
    const s = await scene();
    expect(screen.getByTestId("x-terms-menu").textContent).toBe(said);
    const nodes = (s.setData.mock.lastCall?.[0] as GraphData).nodes.map((n) => n.id);
    expect(nodes).not.toContain("term:2");
  });

  it("keeps the edge types chosen", async () => {
    const view = render(explorer());
    await scene();
    await pick("x-filter-edge-type", "PART_OF");
    expect(screen.getByTestId("x-filter-edge-type")).toHaveTextContent("KIND_OF");
    reload(view);
    await scene();
    expect(screen.getByTestId("x-filter-edge-type")).toHaveTextContent("KIND_OF");
    expect(screen.getByTestId("x-filter-edge-type")).not.toHaveTextContent("PART_OF");
  });

  it("drops an edge type the graph no longer has", async () => {
    setStored("graph3d.ontology.org", JSON.stringify({ edgeTypes: ["KIND_OF", "GONE"] }));
    render(explorer());
    await scene();
    expect(screen.getByTestId("x-filter-edge-type")).toHaveTextContent("KIND_OF");
    expect(screen.getByTestId("x-filter-edge-type")).not.toHaveTextContent("GONE");
  });

  it("keeps the domains chosen", async () => {
    const view = render(explorer());
    await scene();
    await pick("x-filter-domain", "procurement");
    const said = screen.getByTestId("x-filter-domain").textContent;
    reload(view);
    await scene();
    expect(screen.getByTestId("x-filter-domain").textContent).toBe(said);
    expect(said).not.toContain("procurement");
  });
});

describe("the term graph's opening", () => {
  const key = { kind: "ontology-snippet", subject: "term:1" };
  const term = () =>
    render(
      <GraphExplorer
        data={DATA}
        scope={ONTOLOGY_SCOPE}
        preset="ontology"
        depth={TERM_GRAPH_DEPTH}
        focus="term:1"
        snippet
        opensFlat
        settingsKey={key}
        exportName="term"
        testId="snip"
      />,
    );

  it("opens in 2D at one hop for someone with nothing remembered", async () => {
    term();
    expect(await screen.findByTestId("x-lanes")).toBeInTheDocument();
    expect(made.scenes).toHaveLength(0);
    expect(screen.getByRole("radio", { name: "1" })).toBeChecked();
    expect(termPreset(1)).toMatchObject({ depth: 1, flat: true });
  });

  it("keeps 3D for someone who chose it", async () => {
    setStored("graph3d.ontology-snippet.term:1", JSON.stringify({ flat: false }));
    term();
    await waitFor(() => expect(made.scenes).toHaveLength(1));
    expect(screen.queryByTestId("x-lanes")).not.toBeInTheDocument();
  });

  it("shows 2D under a tour, leaving what was remembered as it was", async () => {
    setStored("graph3d.ontology-snippet.term:1", JSON.stringify({ flat: false }));
    render(
      <TourRunningContext.Provider value>
        <GraphExplorer
          data={DATA}
          scope={ONTOLOGY_SCOPE}
          preset="ontology"
          depth={TERM_GRAPH_DEPTH}
          focus="term:1"
          snippet
          opensFlat
          settingsKey={key}
          exportName="term"
          testId="snip"
        />
      </TourRunningContext.Provider>,
    );
    expect(await screen.findByTestId("x-lanes")).toBeInTheDocument();
    expect(made.scenes).toHaveLength(0);
    fireEvent.click(screen.getByRole("radio", { name: "3D" }));
    await waitFor(() => expect(made.scenes).toHaveLength(1));
    fireEvent.click(screen.getByRole("radio", { name: "2D" }));
    await screen.findByTestId("x-lanes");
    expect(JSON.parse(getStored("graph3d.ontology-snippet.term:1") as string)).toEqual({
      flat: false,
    });
  });
});

// Maintainer 2026-12-21: the graph's options -- its hops, Include parameterized tables, Include
// views and 2D/3D -- are kept per browser and per graph, and come back when the graph is
// opened again; an expanded graph opens with its inline graph's options, and a change in either
// shows in the other.
describe("the graph's options, per graph", () => {
  // The term is a column of a parameterized table and of a view: both Include options have
  // something to show.
  const GROUNDED: GraphData = {
    nodes: [
      ...DATA.nodes,
      { id: "t:8", type: "table", label: "recent", view: '"sales"."recent"' },
      { id: "c:8", type: "column", label: "id", parent: "t:8" },
      { id: "t:9", type: "table", label: "lookup", parameterized: true },
      { id: "c:9", type: "column", label: "id", parent: "t:9" },
    ],
    edges: [
      ...DATA.edges,
      { id: "e5", a: "t:8", b: "c:8", kind: "has_column" },
      { id: "e6", a: "term:1", b: "c:8", kind: "term_binding" },
      { id: "e7", a: "t:9", b: "c:9", kind: "has_column" },
      { id: "e8", a: "term:1", b: "c:9", kind: "term_binding" },
    ],
  };
  const surface = (
    testId: string,
    settingsKey: { kind: string; subject: string | null },
    optionsKey?: { kind: string; subject: string | null },
  ) => (
    <GraphExplorer
      data={GROUNDED}
      scope={ONTOLOGY_SCOPE}
      preset="ontology"
      depth={TERM_GRAPH_DEPTH}
      focus="term:1"
      settingsKey={settingsKey}
      optionsKey={optionsKey}
      exportName="term"
      testId={testId}
    />
  );
  const ontology = { kind: "ontology", subject: null };
  const hop = (testId: string, name: string) =>
    within(screen.getByTestId(`${testId}-depth`)).getByRole("radio", { name });
  const box = (testId: string, what: string) =>
    screen.getByTestId(`${testId}-include-${what}`) as HTMLInputElement;
  const dimension = (testId: string, name: string) =>
    within(screen.getByTestId(`${testId}-dimension`)).getByRole("radio", { name });

  it("keeps the hops chosen, a number and All", async () => {
    const first = render(surface("x", ontology));
    await scene();
    expect(hop("x", "1")).toBeChecked();
    fireEvent.click(hop("x", "3"));
    expect(hop("x", "3")).toBeChecked();
    first.unmount();
    made.scenes.length = 0;
    const second = render(surface("x", ontology));
    await scene();
    expect(hop("x", "3")).toBeChecked();
    fireEvent.click(hop("x", "All"));
    second.unmount();
    made.scenes.length = 0;
    render(surface("x", ontology));
    await scene();
    expect(hop("x", "All")).toBeChecked();
  });

  it("keeps Include parameterized tables and Include views", async () => {
    const view = render(surface("x", ontology));
    await scene();
    fireEvent.click(box("x", "parameterized"));
    fireEvent.click(box("x", "views"));
    view.unmount();
    made.scenes.length = 0;
    render(surface("x", ontology));
    await scene();
    expect(box("x", "parameterized").checked).toBe(true);
    expect(box("x", "views").checked).toBe(true);
  });

  it("keeps one graph's options apart from another's", async () => {
    const view = render(surface("x", ontology));
    await scene();
    fireEvent.click(hop("x", "3"));
    fireEvent.click(box("x", "parameterized"));
    fireEvent.click(box("x", "views"));
    fireEvent.click(dimension("x", "2D"));
    view.unmount();
    made.scenes.length = 0;
    render(surface("y", { kind: "product-map", subject: null }));
    await scene();
    expect(hop("y", "1")).toBeChecked();
    expect(box("y", "parameterized").checked).toBe(false);
    expect(box("y", "views").checked).toBe(false);
    expect(dimension("y", "3D")).toBeChecked();
  });

  it("shows a change in the inline graph in its expanded graph, and back", async () => {
    const shared = { kind: "term-graph", subject: "term:1" };
    render(
      <>
        {surface("inline", { kind: "ontology-snippet", subject: "term:1" }, shared)}
        {surface("big", shared)}
      </>,
    );
    // Both are drawn: the inline graph's and the expanded graph's hop controls are there.
    await screen.findByTestId("inline-depth");
    await screen.findByTestId("big-depth");
    fireEvent.click(hop("inline", "2"));
    fireEvent.click(box("inline", "parameterized"));
    expect(hop("big", "2")).toBeChecked();
    expect(box("big", "parameterized").checked).toBe(true);
    fireEvent.click(box("big", "views"));
    fireEvent.click(hop("big", "4"));
    expect(box("inline", "views").checked).toBe(true);
    expect(hop("inline", "4")).toBeChecked();
    fireEvent.click(dimension("big", "2D"));
    await waitFor(() => expect(screen.getAllByTestId("x-lanes")).toHaveLength(2));
  });

  it("leaves the expanded graph's own settings out of the inline graph", async () => {
    const shared = { kind: "term-graph", subject: "term:1" };
    setStored("graph3d.term-graph.term:1", JSON.stringify({ layout: "layered", depth: "3" }));
    render(surface("inline", { kind: "ontology-snippet", subject: "term:1" }, shared));
    await scene();
    expect(hop("inline", "3")).toBeChecked();
    expect(screen.getByRole("radio", { name: "Force" })).toBeChecked();
  });
});
