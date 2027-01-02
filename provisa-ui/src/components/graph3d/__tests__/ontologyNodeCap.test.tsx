// Copyright (c) 2026 Kenneth Stott
// Canary: 9a2f6c18-4d73-4e05-b8a1-3c7e0d5f1b92
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2368: the ontology graph draws at most its kind's node cap -- 2D 1500, 3D 600. Over it no
// scene is made, no lane diagram built and no layout run (the page stays responsive on a 10,000-node
// model); the canvas says how many nodes the view holds against the cap and offers the domain
// selection and the explorer's filters. Under it the graph draws as before.

import { beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "../../../test-utils/render";

const scenes = vi.hoisted(() => [] as unknown[]);
const laneMounts = vi.hoisted(() => ({ count: 0 }));
const layouts = vi.hoisted(() => ({ runs: 0 }));
const lanes = vi.hoisted(() => ({ builds: 0 }));
const menu = vi.hoisted(() => ({ open: vi.fn() }));

vi.mock("../graphScene", () => ({
  GraphScene: class {
    constructor() {
      for (const m of [
        "setTheme",
        "setRotate",
        "setGrid",
        "dispose",
        "resetView",
        "fitToStage",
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
        (this as Record<string, unknown>)[m] = vi.fn();
      scenes.push(this);
    }
  },
}));
vi.mock("../LaneStage", async () => {
  const { useEffect } = await import("react");
  return {
    LaneStage: () => {
      useEffect(() => {
        laneMounts.count += 1;
      }, []);
      return <div data-testid="x-lanes" />;
    },
  };
});
vi.mock("../graphModel", async (importOriginal) => {
  const real = await importOriginal<typeof import("../graphModel")>();
  return {
    ...real,
    layoutGraph: (...a: Parameters<typeof real.layoutGraph>) => {
      layouts.runs += 1;
      return real.layoutGraph(...a);
    },
  };
});
vi.mock("../laneDiagram", async (importOriginal) => {
  const real = await importOriginal<typeof import("../laneDiagram")>();
  return {
    ...real,
    laneDiagram: (...a: Parameters<typeof real.laneDiagram>) => {
      lanes.builds += 1;
      return real.laneDiagram(...a);
    },
  };
});
// One Set for every render, as the provider's state is: a new one each render re-runs every
// effect that depends on it, and one whose answer re-renders the page then runs without end.
const checkedDomains = vi.hoisted(() => new Set<string>());
vi.mock("../../../context/DomainFilterContext", () => ({
  useDomainFilter: () => ({
    domainsEnabled: true,
    domains: ["sales"],
    checkedDomains,
    setDomainMenuOpen: menu.open,
  }),
}));

import { GraphExplorer } from "../GraphExplorer";
import { ONTOLOGY_SCOPE, type GraphData } from "../graphModel";
import { GRAPH_NODE_CAPS } from "../../provisa-graph/cap";

/** `n` terms in one chain: every one is joined, so none is an orphan the view leaves out. */
const model = (n: number): GraphData => ({
  nodes: Array.from({ length: n }, (_, i) => ({
    id: `term:${i}`,
    type: "term" as const,
    label: `Term ${i}`,
    domains: ["sales"],
    status: "approved" as const,
  })),
  edges: Array.from({ length: n - 1 }, (_, i) => ({
    id: `e${i}`,
    a: `term:${i}`,
    b: `term:${i + 1}`,
    kind: "term_edge" as const,
    label: "KIND_OF",
  })),
});

const explorer = (n: number, flat: boolean, snippet = false) => (
  <GraphExplorer
    data={model(n)}
    scope={ONTOLOGY_SCOPE}
    preset="ontology"
    depth={2}
    settingsKey={{ kind: flat ? "cap-2d" : "cap-3d", subject: "term:1" }}
    exportName="ontology"
    testId="x"
    opensFlat={flat}
    snippet={snippet}
  />
);

beforeEach(() => {
  window.localStorage.clear();
  scenes.length = 0;
  laneMounts.count = 0;
  layouts.runs = 0;
  lanes.builds = 0;
  menu.open.mockClear();
});

describe("the caps are one table", () => {
  it("holds a measured cap per graph type", () => {
    expect(GRAPH_NODE_CAPS).toEqual({ erd: 300, lineage: 250, ontology2d: 1500, ontology3d: 600 });
  });
});

describe.each([
  ["3D", false, GRAPH_NODE_CAPS.ontology3d],
  ["2D", true, GRAPH_NODE_CAPS.ontology2d],
])("the ontology %s graph", (_name, flat, cap) => {
  const drawnOnce = () => (flat ? laneMounts.count : scenes.length);

  it("draws a model at the cap", async () => {
    render(explorer(cap, flat));
    await waitFor(() => expect(drawnOnce()).toBe(1));
    expect(screen.queryByTestId("x-over-cap")).not.toBeInTheDocument();
  });

  it("over the cap draws nothing and says the count against the cap", async () => {
    render(explorer(cap + 1, flat));
    const over = await screen.findByTestId("x-over-cap");
    expect(over).toHaveAttribute("data-count", String(cap + 1));
    expect(screen.getByTestId("x-over-cap-message")).toHaveTextContent(
      `${cap + 1} nodes, over the ${cap}`,
    );
    expect(scenes).toHaveLength(0);
    expect(laneMounts.count).toBe(0);
  });

  it("stays responsive on 10,000 nodes: no layout and no lane diagram is run", async () => {
    const t0 = performance.now();
    render(explorer(10_000, flat));
    await screen.findByTestId("x-over-cap");
    expect(screen.getByTestId("x-over-cap")).toHaveAttribute("data-count", "10000");
    expect(layouts.runs).toBe(0);
    expect(lanes.builds).toBe(0);
    expect(drawnOnce()).toBe(0);
    expect(performance.now() - t0).toBeLessThan(5000);
  });

  it("offers the domain selection and the explorer's filters", async () => {
    render(explorer(cap + 1, flat));
    fireEvent.click(await screen.findByTestId("x-over-cap-domains"));
    expect(menu.open).toHaveBeenCalledWith(true);
    fireEvent.click(screen.getByTestId("x-over-cap-filter"));
    const filters = document.querySelector(".g3d-filters") as HTMLElement;
    expect(filters.contains(document.activeElement)).toBe(true);
  });
});

describe("a snippet over its cap", () => {
  it("says the count and offers the domain selection, but no filter it does not have", async () => {
    render(explorer(GRAPH_NODE_CAPS.ontology3d + 1, false, true));
    await screen.findByTestId("x-over-cap");
    expect(screen.getByTestId("x-over-cap-domains")).toBeInTheDocument();
    expect(screen.queryByTestId("x-over-cap-filter")).not.toBeInTheDocument();
    expect(scenes).toHaveLength(0);
  });
});
