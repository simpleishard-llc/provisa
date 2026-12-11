// Copyright (c) 2026 SimpleIsHard LLC
// Canary: 2b8f6e41-9a3c-4d75-8e02-c1f7a5d93b64
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2281 (amended 2026-12-03, THE ENTITY MAP IS THE ONTOLOGY GRAPH FLIPPED): the Entities map is
// the ontology's lane diagram with its lanes reversed and filtered -- the terms that have an entity
// block, then the other terms, then columns, then tables; between two entities only their PART_OF
// and RELATED_TO links; no products. (AN ENTITY IS A PROPERTY OF ITS TERM:) a term with an entity
// block carries its entity badge, a key line naming its kind.

import { describe, expect, it } from "vitest";
import type { GraphData } from "../graphModel";
import {
  ENTITY_LANES,
  LANES,
  connectedTo,
  entitiesOnly,
  laneDiagram,
  laneMermaid,
} from "../laneDiagram";
import { laneGraph } from "../laneGraph";

const DATA: GraphData = {
  nodes: [
    { id: "term:1", type: "term", label: "party", entity: "resolved" },
    { id: "term:2", type: "term", label: "organization", entity: "keyed" },
    { id: "term:3", type: "term", label: "email_address" },
    { id: "term:4", type: "term", label: "contact" },
    { id: "t:9", type: "table", label: "customers" },
    { id: "c:9:email", type: "column", label: "email", parent: "t:9" },
    { id: "p:crm", type: "product", label: "crm" },
  ],
  edges: [
    { id: "e1", a: "term:1", b: "term:2", kind: "term_edge", label: "RELATED_TO" },
    { id: "e2", a: "term:2", b: "term:1", kind: "term_edge", label: "PART_OF" },
    { id: "e3", a: "term:1", b: "term:2", kind: "term_edge", label: "SYNONYM_OF" },
    { id: "e4", a: "term:3", b: "term:1", kind: "term_edge", label: "KIND_OF" },
    { id: "e5", a: "term:4", b: "term:3", kind: "term_edge", label: "RELATED_TO" },
    { id: "e6", a: "term:3", b: "c:9:email", kind: "term_binding" },
    { id: "e7", a: "p:crm", b: "t:9", kind: "member" },
  ],
};

const flipped = () => laneDiagram(DATA, DATA, new Set(), true);

describe("the entity map", () => {
  it("lays the ontology's lanes out reversed: entities, terms, columns, tables", () => {
    const d = flipped();
    expect(d.lanes).toEqual(ENTITY_LANES);
    expect(d.lanes).toEqual(["entity", "term", "column", "table"]);
    expect(d.beside).toBe("entity");
    expect(d.lane.get("term:1")).toBe("entity");
    expect(d.lane.get("term:2")).toBe("entity");
    expect(d.lane.get("term:3")).toBe("term");
    expect(d.lane.get("c:9:email")).toBe("column");
    expect(d.lane.get("t:9")).toBe("table");
    // No products: they are the ontology's lane.
    expect(d.lane.has("p:crm")).toBe(false);
    expect(d.graph.nodes.map((n) => n.id)).toEqual([
      "term:1",
      "term:2",
      "term:3",
      "term:4",
      "c:9:email",
      "t:9",
    ]);
  });

  it("joins two entities only by PART_OF and RELATED_TO, and an entity to the terms it reaches", () => {
    const d = flipped();
    const between = [...d.links, ...d.arcs]
      .filter((k) => d.lane.get(k.from) === "entity" && d.lane.get(k.to) === "entity")
      .map((k) => k.label)
      .sort();
    expect(between).toEqual(["PART_OF", "RELATED_TO"]);
    // The term an entity reaches stands in the next lane, its line running across.
    expect(d.links.some((k) => k.from === "term:1" && k.to === "term:3")).toBe(true);
    // Links among the other terms are the ontology's, not the map's.
    expect([...d.links, ...d.arcs].some((k) => k.from === "term:4" || k.to === "term:4")).toBe(
      false,
    );
  });

  // REQ-2281 rule 3 (amended 2026-12-03): a link between two entities is named by its alias when
  // one is set; its type still decides that it is drawn, and the ontology's diagram keeps the type.
  it("names a link between two entities by its alias, the ontology by its type", () => {
    const aliased: GraphData = {
      ...DATA,
      edges: DATA.edges.map((e) => (e.id === "e1" ? { ...e, alias: "DEALS_WITH" } : e)),
    };
    const d = laneDiagram(aliased, aliased, new Set(), true);
    const between = [...d.links, ...d.arcs]
      .filter((k) => d.lane.get(k.from) === "entity" && d.lane.get(k.to) === "entity")
      .map((k) => k.label)
      .sort();
    expect(between).toEqual(["DEALS_WITH", "PART_OF"]);
    const ontology = laneDiagram(aliased, aliased, new Set());
    expect([...ontology.links, ...ontology.arcs].map((k) => k.label)).toContain("RELATED_TO");
    expect([...ontology.links, ...ontology.arcs].map((k) => k.label)).not.toContain("DEALS_WITH");
  });

  it("brings an entity's terms, their columns and those columns' tables forward", () => {
    const reached = connectedTo(flipped(), "term:1").nodes;
    expect(reached.has("term:3")).toBe(true);
    expect(reached.has("c:9:email")).toBe(true);
    expect(reached.has("t:9")).toBe(true);
  });

  it("writes its lanes into Mermaid in its own order", () => {
    const text = laneMermaid(
      flipped(),
      (l) => l,
      (n) => `+${n}`,
    );
    const lanes = text
      .split("\n")
      .filter((l) => l.trim().startsWith("subgraph"))
      .map((l) => l.trim().split(/[[\s]/)[1]);
    expect(lanes).toEqual(["lane_entity", "lane_term", "lane_column", "lane_table"]);
  });

  it("opens on the entities alone, with the links between them", () => {
    const only = entitiesOnly(DATA);
    expect(only.nodes.map((n) => n.id)).toEqual(["term:1", "term:2"]);
    expect(only.edges.map((e) => e.id)).toEqual(["e1", "e2", "e3"]);
    const d = laneDiagram(only, DATA, new Set(), true);
    expect(d.graph.nodes.map((n) => n.id)).toEqual(["term:1", "term:2"]);
  });

  it("leaves the ontology's diagram as it was", () => {
    const d = laneDiagram(DATA, DATA, new Set());
    expect(d.lanes).toEqual(LANES);
    expect(d.beside).toBe("term");
    expect(d.lane.get("term:1")).toBe("term");
    expect(d.lane.get("p:crm")).toBe("product");
  });
});

describe("the entity badge", () => {
  it("is a key line naming the kind of a term's entity block", () => {
    const spec = laneGraph(
      laneDiagram(DATA, DATA, new Set()),
      (n) => `+${n}`,
      (k) => `entity:${k}`,
    );
    const lines = (id: string) => spec.nodes.find((n) => n.id === id)?.lines;
    expect(lines("term:1")).toEqual([{ text: "entity:resolved", key: true }]);
    expect(lines("term:2")).toEqual([{ text: "entity:keyed", key: true }]);
    expect(lines("term:3")).toBeUndefined();
  });
});
