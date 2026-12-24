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
// block, then the other terms, then columns, then tables; between two entities their table
// relationships alone (amended 2026-12-23); no products. (AN ENTITY IS A PROPERTY OF ITS TERM:) a term with an entity
// block carries its entity badge, a key line naming its kind.

import { describe, expect, it } from "vitest";
import type { GraphData } from "../graphModel";
import {
  ENTITY_LANES,
  LANES,
  connectedTo,
  entitiesOnly,
  laneDiagram,
  entityLinks,
  laneMermaid,
  relatedEntities,
  type EntityLink,
  type LaneDiagram,
} from "../laneDiagram";
import type { StatingRelationship } from "../../../api/entityGraph";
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

const LINKS: EntityLink[] = [
  { name: "DEALS_WITH", from: "term:1", to: "term:2", hierarchical: false },
  { name: "OWNS", from: "term:2", to: "term:1", hierarchical: true },
];

const flipped = () => laneDiagram(DATA, DATA, new Set(), LINKS);

/** The names of the lines between two entities. */
const between = (d: LaneDiagram) =>
  [...d.links, ...d.arcs]
    .filter((k) => d.lane.get(k.from) === "entity" && d.lane.get(k.to) === "entity")
    .map((k) => k.label)
    .sort();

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

  // REQ-2281 (amended 2026-12-23, TABLE RELATIONSHIPS ARE THE ENTITY EDGES).
  it("joins two entities by their table relationships alone, each by its name", () => {
    const d = flipped();
    // The PART_OF, RELATED_TO and SYNONYM_OF term links between them draw no line.
    expect(between(d)).toEqual(["DEALS_WITH", "OWNS"]);
    // The term an entity reaches stands in the next lane, its line running across.
    expect(d.links.some((k) => k.from === "term:1" && k.to === "term:3")).toBe(true);
    // Links among the other terms are the ontology's, not the map's.
    expect([...d.links, ...d.arcs].some((k) => k.from === "term:4" || k.to === "term:4")).toBe(
      false,
    );
  });

  it("draws no line between two entities no table relationship joins", () => {
    expect(between(laneDiagram(DATA, DATA, new Set(), []))).toEqual([]);
  });

  it("runs a relationship from its source to its target, a hierarchy's parent above", () => {
    const d = flipped();
    expect(d.arcs).toEqual([
      expect.objectContaining({ from: "term:1", to: "term:2", label: "DEALS_WITH" }),
    ]);
    expect(d.links).toContainEqual(
      expect.objectContaining({ from: "term:1", to: "term:2", label: "OWNS" }),
    );
    expect(d.graph.edges.filter((e) => e.kind === "relationship")).toEqual([
      expect.objectContaining({ a: "term:1", b: "term:2", label: "DEALS_WITH" }),
      expect.objectContaining({ a: "term:2", b: "term:1", label: "OWNS" }),
    ]);
  });

  it("keeps two relationships of one entity with itself two lines", () => {
    const within = (name: string, hierarchical = false): EntityLink => ({
      name,
      from: "term:1",
      to: "term:1",
      hierarchical,
    });
    const d = laneDiagram(DATA, DATA, new Set(), [
      within("LITTERMATE"),
      within("BONDED_PAIR"),
      within("CHILD_OF", true),
    ]);
    expect(d.arcs.map((k) => k.label)).toEqual(["LITTERMATE", "BONDED_PAIR", "CHILD_OF"]);
    expect(new Set(d.arcs.map((k) => k.id)).size).toBe(3);
  });

  it("reads its edges from the table relationships, by the entities' names", () => {
    const states = (name: string, from: string, to: string, id = name) =>
      ({
        relationship_id: id,
        edge_type: name,
        from_entity: from,
        to_entity: to,
        hierarchical: false,
      }) as StatingRelationship;
    expect(
      entityLinks(DATA, [
        states("DEALS_WITH", "party", "organization"),
        // Another relationship of the name between the same two is the same edge.
        states("DEALS_WITH", "party", "organization", "second"),
        // An entity the reader's graph lacks, and a term that is no entity.
        states("LIVES_IN", "party", "country"),
        states("REACHED_AT", "party", "email_address"),
      ]),
    ).toEqual([LINKS[0]]);
  });

  it("brings a focus's related entities, by hops, and no other", () => {
    const all: GraphData = {
      nodes: ["1", "2", "5"].map((n) => ({
        id: `term:${n}`,
        type: "term",
        label: n,
        entity: "resolved",
      })),
      edges: [],
    };
    const links = [
      LINKS[0],
      { name: "BASED_IN", from: "term:2", to: "term:5", hierarchical: false },
    ];
    const ids = (depth: number) => relatedEntities(all, ["term:1"], links, depth).map((n) => n.id);
    expect(ids(1)).toEqual(["term:2"]);
    expect(ids(2)).toEqual(["term:2", "term:5"]);
    expect(ids(Infinity)).toEqual(["term:2", "term:5"]);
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
      (s) => s,
    );
    const lanes = text
      .split("\n")
      .filter((l) => l.trim().startsWith("subgraph"))
      .map((l) => l.trim().split(/[[\s]/)[1]);
    expect(lanes).toEqual(["lane_entity", "lane_term", "lane_column", "lane_table"]);
  });

  it("opens on the entities alone", () => {
    const only = entitiesOnly(DATA);
    expect(only.nodes.map((n) => n.id)).toEqual(["term:1", "term:2"]);
    const d = laneDiagram(only, DATA, new Set(), LINKS);
    expect(d.graph.nodes.map((n) => n.id)).toEqual(["term:1", "term:2"]);
    expect(between(d)).toEqual(["DEALS_WITH", "OWNS"]);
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
