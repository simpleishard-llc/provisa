// Copyright (c) 2026 SimpleIsHard LLC
// Canary: 2b8f6e41-9a3c-4d75-8e02-c1f7a5d93b64
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2281 (AN ENTITY IS A PROPERTY OF ITS TERM): in the ontology's lane diagram a term with an entity
// block stands among the terms and carries its entity badge, a key line naming its kind.

import { describe, expect, it } from "vitest";
import type { GraphData } from "../graphModel";
import { connectedTo, laneDiagram, laneMermaid } from "../laneDiagram";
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

describe("a term with an entity block", () => {
  const drawn = () => laneDiagram(DATA, DATA, new Set());
  it("stands in the term lane, right of the columns, tables and products", () => {
    const d = drawn();
    expect(["term:1", "term:3", "c:9:email", "t:9", "p:crm"].map((id) => d.lane.get(id))).toEqual([
      "term",
      "term",
      "column",
      "table",
      "product",
    ]);
  });

  it("brings its terms, their columns and those columns' tables forward", () => {
    const reached = connectedTo(drawn(), "term:1").nodes;
    for (const id of ["term:3", "c:9:email", "t:9"]) expect(reached.has(id)).toBe(true);
  });

  it("is written into Mermaid in the lanes' order", () => {
    const text = laneMermaid(
      drawn(),
      (l) => l,
      (n) => `+${n}`,
      (s) => s,
      (g) => g,
    );
    expect([...text.matchAll(/subgraph (lane_\w+)/g)].map((m) => m[1])).toEqual([
      "lane_product",
      "lane_table",
      "lane_column",
      "lane_term",
    ]);
  });
});

describe("the entity badge", () => {
  it("is a key line naming the kind of a term's entity block", () => {
    const spec = laneGraph(
      laneDiagram(DATA, DATA, new Set()),
      (n) => `+${n}`,
      (k) => `entity:${k}`,
      (g) => g,
      (r) => `role:${r}`,
    );
    const lines = (id: string) => spec.nodes.find((n) => n.id === id)?.lines;
    expect(lines("term:1")).toEqual([{ text: "entity:resolved", key: true }]);
    expect(lines("term:2")).toEqual([{ text: "entity:keyed", key: true }]);
    expect(lines("term:3")).toBeUndefined();
  });
});
