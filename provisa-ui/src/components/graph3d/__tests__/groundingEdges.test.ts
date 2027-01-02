// Copyright (c) 2026 Kenneth Stott
// Canary: 7e2c90b4-1f6d-4a85-b3e7-96d05a8c41f2
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2141 (NAMED GROUNDING EDGES): the graph names each grounding as the server derives it: class
// (a table), own (a column of a table the term classes) or ref (a column of any other table), in
// the panel, on the lane diagram's lines and in its Mermaid text.

import cytoscape from "cytoscape";
import type { TFunction } from "i18next";
import { describe, expect, it } from "vitest";
import { graphElements } from "../../provisa-graph/model";
import { graphStylesheet } from "../../provisa-graph/stylesheet";
import { graphTokens } from "../../provisa-graph/tokens";
import { edgeText } from "../entitySources";
import { laneDiagram, laneMermaid } from "../laneDiagram";
import { laneGraph } from "../laneGraph";
import { glossaryGraph, productMapGraph, type ProductRow, type TermRow } from "../ontologyData";

const TERM = {
  id: 1,
  name: "customer",
  refCount: 2,
  deprecated: false,
  retired: false,
  status: "approved",
  grounding: "grounded",
  tables: [{ id: 2, tableName: "customers", domainId: "sales" }],
  refs: [
    {
      columnKey: "2:id",
      columnName: "id",
      tableId: 2,
      tableName: "customers",
      domainId: "sales",
      edgeKind: "own",
    },
    {
      columnKey: "4:customer_id",
      columnName: "customer_id",
      tableId: 4,
      tableName: "orders",
      domainId: "sales",
      edgeKind: "ref",
    },
  ],
} as unknown as TermRow;

const NAMES = { "t:2": "class", "c:2:id": "own", "c:4:customer_id": "ref" };
const t = ((key: string) => key) as unknown as TFunction;

describe("a grounding's name in the ontology graph", () => {
  it.each([
    ["the Ontology's", glossaryGraph([TERM], [])],
    ["the Product map's", productMapGraph([TERM], [])],
  ])("is the server's, in %s graph", (_what, graph) => {
    const bindings = graph.edges.filter((e) => e.kind === "term_binding");
    expect(Object.fromEntries(bindings.map((e) => [e.b, e.grounding]))).toEqual(NAMES);
    expect(Object.fromEntries(bindings.map((e) => [e.b, edgeText(t, e, null)]))).toEqual({
      "t:2": "glossaryTab.groundingEdge_class",
      "c:2:id": "glossaryTab.groundingEdge_own",
      "c:4:customer_id": "glossaryTab.groundingEdge_ref",
    });
  });

  it("is read with a product's own columns", () => {
    const product = {
      id: "p",
      name: "orders",
      domainId: "sales",
      dataProductTables: [
        {
          registeredTable: {
            id: 4,
            tableName: "orders",
            domainId: "sales",
            tableColumns: [
              {
                columnName: "buyer_id",
                columnKey: "4:buyer_id",
                glossaryRef: [{ termId: 1, edgeKind: "ref" }],
              },
            ],
          },
        },
      ],
    } as unknown as ProductRow;
    const graph = productMapGraph([{ ...TERM, refs: [], tables: [] }], [], [product]);
    expect(graph.edges.find((e) => e.kind === "term_binding")).toMatchObject({
      b: "c:4:buyer_id",
      grounding: "ref",
    });
  });

  it("is drawn on the lane diagram's lines and written in its Mermaid text", () => {
    const data = glossaryGraph([TERM], []);
    const d = laneDiagram(data, data, new Set());
    const spec = laneGraph(
      d,
      (n) => `+${n}`,
      (k) => k,
      (g) => `is ${g}`,
      (r) => r,
    );
    expect(
      Object.fromEntries(
        spec.edges.filter((e) => e.label).map((e) => [e.source, [e.target, e.label]]),
      ),
    ).toEqual({
      "t:2": ["term:1", "is class"],
      "c:2:id": ["term:1", "is own"],
      "c:4:customer_id": ["term:1", "is ref"],
    });
    // Each stands beside its own column or table, not where the lines meet at the term.
    const cy = cytoscape({
      headless: true,
      styleEnabled: true,
      elements: graphElements(spec) as unknown as Parameters<typeof cytoscape>[0]["elements"],
      style: graphStylesheet(graphTokens(false)) as unknown as Parameters<
        typeof cytoscape
      >[0]["style"],
    });
    const binding = cy.edges('[source = "c:2:id"][target = "term:1"]');
    expect([binding.style("source-label"), binding.style("label")]).toEqual(["is own", ""]);
    cy.destroy();
    const text = laneMermaid(
      d,
      (l) => l,
      (n) => `+${n}`,
      (s) => s,
      (g) => g,
    );
    expect([...text.matchAll(/-->\|"(\w+)"\|/g)].map((m) => m[1]).sort()).toEqual([
      "class",
      "own",
      "ref",
    ]);
  });
});
