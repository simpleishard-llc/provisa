// Copyright (c) 2026 Kenneth Stott
// Canary: 9a7e4c21-6b3d-4f58-8e0a-1d5c2b7f3e96
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2128: the graph engine's layers, filters and layouts; REQ-2174: the one ontology's presets.

import { describe, expect, it } from "vitest";
import {
  NO_FILTERS,
  ONTOLOGY_SCOPE,
  availableLayers,
  layoutGraph,
  visibleGraph,
  type GraphData,
  type LayerId,
} from "../graphModel";
import { DATA, ENGINE_PRESETS, ENGINE_SCOPE } from "./fixture";

const ids = (g: GraphData) => g.nodes.map((n) => n.id).sort();
const kinds = (g: GraphData) => [...new Set(g.edges.map((e) => e.kind))].sort();
const preset = (p: keyof typeof ENGINE_PRESETS) => new Set<LayerId>(ENGINE_PRESETS[p].layers);

describe("the engine's layers", () => {
  it("offers only the layers the data has something in", () => {
    const noLineage = { ...DATA, edges: DATA.edges.filter((e) => e.kind !== "lineage") };
    expect(availableLayers(DATA, ENGINE_SCOPE).has("lineage")).toBe(true);
    expect(availableLayers(noLineage, ENGINE_SCOPE).has("lineage")).toBe(false);
  });

  it("All draws every part of the product but its relationships to outside tables", () => {
    const g = visibleGraph(DATA, preset("all"), NO_FILTERS, new Set(), ENGINE_SCOPE);
    expect(kinds(g)).not.toContain("relationship_outside");
    expect(ids(g)).not.toContain("t:invoices");
    expect(kinds(g)).toEqual(
      expect.arrayContaining(["member", "command", "checks", "profiled", "tagged", "lineage"]),
    );
  });

  it("folds a table's columns into it until it is expanded", () => {
    const folded = visibleGraph(DATA, preset("all"), NO_FILTERS, new Set(), ENGINE_SCOPE);
    expect(ids(folded)).not.toContain("c:customers.email");
    // The term's binding lands on the table the column is folded into.
    expect(folded.edges.find((e) => e.kind === "term_binding")).toMatchObject({
      a: "term:1",
      b: "t:customers",
    });
    const open = visibleGraph(
      DATA,
      preset("all"),
      NO_FILTERS,
      new Set(["t:customers"]),
      ENGINE_SCOPE,
    );
    expect(ids(open)).toContain("c:customers.email");
    expect(open.edges.find((e) => e.kind === "term_binding")?.b).toBe("c:customers.email");
  });

  it("removing the tags layer removes only the tags and their edges", () => {
    const on = visibleGraph(DATA, preset("all"), NO_FILTERS, new Set(), ENGINE_SCOPE);
    const layers = preset("all");
    layers.delete("tags");
    const off = visibleGraph(DATA, layers, NO_FILTERS, new Set(), ENGINE_SCOPE);
    expect(ids(on).filter((id) => !ids(off).includes(id))).toEqual(["g:gold"]);
    expect(on.edges.length - off.edges.length).toBe(2);
    expect(kinds(off)).not.toContain("tagged");
  });

  it("the one ontology offers its Ontology and Taxonomy presets alone", () => {
    expect(ONTOLOGY_SCOPE.presetOrder).toEqual(["ontology", "taxonomy"]);
  });

  it("Products draws products by domain and the links between them", () => {
    const g = visibleGraph(DATA, preset("products"), NO_FILTERS, new Set(), ENGINE_SCOPE);
    expect(ids(g)).toEqual(["d:finance", "d:sales", "p:billing", "p:c360"]);
    expect(g.edges.find((e) => e.kind === "product_link")?.paths).toBe(2);
  });

  it("Ontology draws terms, their edges, the bound columns and the products owning them", () => {
    const g = visibleGraph(DATA, preset("ontology"), NO_FILTERS, new Set(), ENGINE_SCOPE);
    expect(ids(g)).toEqual(
      expect.arrayContaining(["term:1", "term:2", "c:customers.email", "p:c360"]),
    );
    expect(ids(g)).not.toContain("t:customers");
    expect(g.edges.find((e) => e.kind === "owns")).toMatchObject({
      a: "p:c360",
      b: "c:customers.email",
    });
  });
});

describe("a graph laid out flat (REQ-2174, 2D)", () => {
  it.each(["force", "layered"] as const)(
    "puts every node of a %s layout in one plane",
    (layout) => {
      const g = visibleGraph(DATA, preset("all"), NO_FILTERS, new Set(), ENGINE_SCOPE);
      const at = layoutGraph(g, layout, 1, true);
      expect(at.size).toBe(g.nodes.length);
      for (const [, p] of at) expect(p[2]).toBe(0);
      // No two nodes on one spot.
      const spots = new Set([...at.values()].map((p) => `${p[0].toFixed(3)},${p[1].toFixed(3)}`));
      expect(spots.size).toBe(at.size);
    },
  );

  it("spreads a flat force layout as wide as the 3D one", () => {
    const g = visibleGraph(DATA, preset("all"), NO_FILTERS, new Set(), ENGINE_SCOPE);
    const reach = (at: Map<string, [number, number, number]>) =>
      Math.max(...[...at.values()].map((p) => Math.hypot(...p)));
    expect(reach(layoutGraph(g, "force", 1, true))).toBeCloseTo(reach(layoutGraph(g, "force")), 6);
  });
});

describe("the engine's filters", () => {
  const all = new Set<LayerId>(["products", "tables", "commands", "quality", "tags", "ontology"]);

  it("a domain filter applies to every layer", () => {
    const g = visibleGraph(
      DATA,
      all,
      { ...NO_FILTERS, domains: ["finance"] },
      new Set(),
      ENGINE_SCOPE,
    );
    expect(ids(g)).toEqual(["d:finance", "p:billing"]);
  });

  it("a sensitivity filter keeps what carries it, and what hangs only off the rest goes", () => {
    const g = visibleGraph(
      DATA,
      all,
      { ...NO_FILTERS, sensitivities: ["pii"] },
      new Set(),
      ENGINE_SCOPE,
    );
    expect(ids(g)).toContain("t:customers");
    expect(ids(g)).not.toContain("t:orders");
    expect(ids(g)).not.toContain("k:orders_dq");
  });

  it("a tag filter keeps the tag and what carries it", () => {
    const g = visibleGraph(DATA, all, { ...NO_FILTERS, tags: ["gold"] }, new Set(), ENGINE_SCOPE);
    expect(ids(g)).toEqual(expect.arrayContaining(["g:gold", "p:c360", "t:customers"]));
    expect(ids(g)).not.toContain("t:orders");
  });

  it("a focus product keeps what is reached from it, not through another product", () => {
    const g = visibleGraph(
      DATA,
      preset("all"),
      { ...NO_FILTERS, focus: ["p:billing"] },
      new Set(),
      ENGINE_SCOPE,
    );
    expect(ids(g)).toEqual(["d:finance", "p:billing", "p:c360"]);
  });
});

describe("column lineage (REQ-2129)", () => {
  const withColumns: GraphData = {
    nodes: [...DATA.nodes, { id: "c:9:amount", type: "column", label: "raw.orders.amount" }],
    edges: [
      ...DATA.edges,
      { id: "cl", a: "c:9:amount", b: "c:orders.total", kind: "column_lineage", label: "sales.v" },
    ],
  };

  it("draws a column's upstream columns once its table is expanded, and not before", () => {
    const folded = visibleGraph(withColumns, preset("all"), NO_FILTERS, new Set(), ENGINE_SCOPE);
    expect(kinds(folded)).not.toContain("column_lineage");
    expect(ids(folded)).not.toContain("c:9:amount");
    const open = visibleGraph(
      withColumns,
      preset("all"),
      NO_FILTERS,
      new Set(["t:orders"]),
      ENGINE_SCOPE,
    );
    expect(open.edges.find((e) => e.kind === "column_lineage")).toMatchObject({
      a: "c:9:amount",
      b: "c:orders.total",
    });
  });
});
