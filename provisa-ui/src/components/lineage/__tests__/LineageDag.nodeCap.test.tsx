// Copyright (c) 2026 Kenneth Stott
// Canary: 5e1c7a93-2b48-4d60-9f3a-8c0d6b2e4a17
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2368: the lineage graph draws at most its node cap (250). Over it nothing is drawn and no
// layout is asked of ELK (the page stays responsive on a 10,000-node model); the canvas says how
// many nodes the view holds against the cap and offers the domain selection and the lineage filter,
// whose result the cap then counts. The real cytoscape, headless; ELK's questions are counted.

import { useState } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "../../../test-utils/render";
import type { LineageGraphData } from "../../../api/lineage";
import { GRAPH_NODE_CAPS } from "../../provisa-graph/cap";
import { filterLineage } from "../lineage-filter";

const elk = vi.hoisted(() => ({ asked: 0 }));
const menu = vi.hoisted(() => ({ open: vi.fn() }));

vi.mock("elkjs/lib/elk.bundled.js", () => ({
  default: class {
    layout() {
      elk.asked += 1;
      return new Promise(() => undefined);
    }
  },
}));
vi.mock("cytoscape", async (importOriginal) => {
  type Real = ((...a: unknown[]) => unknown) & { use: (e: unknown) => void };
  const real = (await importOriginal<{ default: Real }>()).default;
  const make = (...args: unknown[]) => {
    if (typeof args[0] === "string") return real(...args);
    const o = args[0] as Record<string, unknown>;
    return real({ ...o, container: undefined, headless: true, styleEnabled: true });
  };
  return { default: Object.assign(make, { use: real.use.bind(real) }) };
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

import { LineageDag } from "../LineageDag";

/** `n` derived columns, each its own node, chained by edges: relation `r<i>`, column `c<i>`. */
const lineage = (n: number): LineageGraphData => ({
  nodes: Array.from({ length: n }, (_, i) => ({
    id: `n${i}`,
    column: `c${i}`,
    relation: `r${i}`,
    kind: "derived" as const,
    materialized: false,
  })),
  edges: Array.from({ length: n - 1 }, (_, i) => ({
    source: `n${i}`,
    target: `n${i + 1}`,
    transform: `c${i}`,
    ops: [{ name: `c${i}`, kind: "identity" as const }],
  })),
  outputs: [`n${n - 1}`],
  cycles: [],
});

const collapsedAll = (g: LineageGraphData) => new Set(g.nodes.map((n) => n.relation as string));

beforeEach(() => {
  elk.asked = 0;
  menu.open.mockClear();
});

describe("the lineage cap", () => {
  it("is the lineage entry of the one table of caps", () => {
    expect(GRAPH_NODE_CAPS.lineage).toBe(250);
  });

  it("draws a graph whose collapsed relations are at the cap", async () => {
    const g = lineage(GRAPH_NODE_CAPS.lineage);
    render(<LineageDag graph={g} collapsedRelations={collapsedAll(g)} />);
    await waitFor(() => expect(elk.asked).toBe(1));
    expect(screen.queryByTestId("lineage-dag-over-cap")).not.toBeInTheDocument();
  });

  it("over the cap draws nothing, asks ELK nothing, and says the count against the cap", async () => {
    const g = lineage(GRAPH_NODE_CAPS.lineage + 1);
    render(<LineageDag graph={g} collapsedRelations={collapsedAll(g)} />);
    const over = await screen.findByTestId("lineage-dag-over-cap");
    expect(over).toHaveAttribute("data-count", String(GRAPH_NODE_CAPS.lineage + 1));
    expect(screen.getByTestId("lineage-over-cap-message")).toHaveTextContent(
      `${GRAPH_NODE_CAPS.lineage + 1} nodes, over the ${GRAPH_NODE_CAPS.lineage}`,
    );
    expect(elk.asked).toBe(0);
  });

  it("stays responsive on 10,000 nodes", async () => {
    const g = lineage(10_000);
    const t0 = performance.now();
    render(<LineageDag graph={g} collapsedRelations={collapsedAll(g)} />);
    await screen.findByTestId("lineage-dag-over-cap");
    expect(elk.asked).toBe(0);
    expect(performance.now() - t0).toBeLessThan(5000);
  });

  it("offers the domain selection, and the filter where the view has one", async () => {
    const g = lineage(GRAPH_NODE_CAPS.lineage + 1);
    render(
      <LineageDag
        graph={g}
        collapsedRelations={collapsedAll(g)}
        filter=""
        onFilter={() => undefined}
      />,
    );
    fireEvent.click(await screen.findByTestId("lineage-over-cap-domains"));
    expect(menu.open).toHaveBeenCalledWith(true);
    fireEvent.click(screen.getByTestId("lineage-over-cap-filter"));
    expect(screen.getByTestId("lineage-filter")).toHaveFocus();
  });

  it("offers no filter button where the view has no filter", async () => {
    const g = lineage(GRAPH_NODE_CAPS.lineage + 1);
    render(<LineageDag graph={g} collapsedRelations={collapsedAll(g)} />);
    await screen.findByTestId("lineage-over-cap-message");
    expect(screen.queryByTestId("lineage-over-cap-filter")).not.toBeInTheDocument();
  });

  it("counts what the filter leaves: typing a narrowing filter draws the graph", async () => {
    const full = lineage(GRAPH_NODE_CAPS.lineage + 50);
    function Page() {
      const [q, setQ] = useState("");
      const g = filterLineage(full, q);
      return (
        <LineageDag graph={g} collapsedRelations={collapsedAll(g)} filter={q} onFilter={setQ} />
      );
    }
    render(<Page />);
    await screen.findByTestId("lineage-dag-over-cap");
    expect(elk.asked).toBe(0);
    // r29, r290-r299: eleven relations remain.
    fireEvent.change(screen.getByTestId("lineage-filter"), { target: { value: "r29" } });
    await waitFor(() => expect(screen.queryByTestId("lineage-dag-over-cap")).not.toBeInTheDocument());
    await waitFor(() => expect(elk.asked).toBe(1));
  });
});

describe("the lineage filter", () => {
  const g = lineage(30);

  it("keeps every node for an empty filter", () => {
    expect(filterLineage(g, "")).toBe(g);
  });

  it("keeps the nodes whose relation or column matches, and the edges between them", () => {
    const kept = filterLineage(g, "r1");
    expect(kept.nodes.map((n) => n.id).sort()).toEqual(
      ["n1", ...Array.from({ length: 10 }, (_, i) => `n${10 + i}`)].sort(),
    );
    // n10..n19 are chained, n1 is joined to none of them.
    expect(kept.edges).toHaveLength(9);
  });

  it("matches a column as well as a relation", () => {
    expect(filterLineage(g, "c7").nodes.map((n) => n.id)).toEqual(["n7"]);
  });
});
