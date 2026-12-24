// Copyright (c) 2026 Kenneth Stott
// Canary: d2c65bfe-825b-4c8e-b30c-1bfa219f2d4e
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2174 (amended 2026-11-26): All hops opens as one Cypher variable-length query from the terms
// the root read. It walks the term links alone -- typed, its ends terms, as far as the view's walk
// went -- and answers each term reached once with the links between them, never every path
// through the whole graph (an untyped, unbounded [*] timed out over 185k nodes, 2026-11-28).

import { afterEach, describe, expect, it, vi } from "vitest";
import {
  allHopsCypher,
  cypherAsSparql,
  drawnCypher,
  termsCypherGraph,
  TERMS_ONLY,
  type Shown,
  type TermsGraph,
} from "../ontologyCypher";
import { glossaryGraph, termEdges, type TermRow } from "../ontologyData";
import { withoutParameterized, withoutViews } from "../graphModel";
import { DERIVED_SOURCE_ID } from "../../../types/admin";
import WALKS from "./ontologyWalks.json";

vi.mock("../../../api/metaGraph", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../api/metaGraph")>()),
  metaReader: async () => ({ schema: null, roots: new Map() }),
  rootQuery: () => "query OntologyTermsTable { registered_tables { id } }",
  dataGraphql: async () => ({
    registered_tables: [
      { id: 41, domainId: "ontology", tableName: "_terms" },
      { id: 9, domainId: "meta", tableName: "table_columns" },
      { id: 8, domainId: "meta", tableName: "registered_tables" },
      { id: 7, domainId: "meta", tableName: "data_products" },
      { id: 6, domainId: "meta", tableName: "domains" },
    ],
  }),
}));

const GRAPH: TermsGraph = {
  label: "Ontology:Terms",
  links: ["KIND_OF", "PART_OF", "RELATED_TO"],
  columns: { type: "REFERENCED_BY", label: "Meta:TableColumns" },
  columnTable: { type: "TABLE_COLUMNS", label: "Meta:RegisteredTables" },
  tables: { type: "GROUNDS", label: "Meta:RegisteredTables" },
  products: { type: "PRODUCT", label: "Meta:DataProducts" },
  domains: null,
  // Each label's properties as the server serves them (snake_case here).
  properties: {
    "Ontology:Terms": ["id", "name", "term_domains"],
    "Meta:TableColumns": ["column_key", "domain_id"],
    "Meta:RegisteredTables": ["id", "domain_id", "table_name"],
    "Meta:DataProducts": ["id", "domain_id", "name"],
  },
};
const NONE = TERMS_ONLY;
/** REQ-2143 (amended 2026-12-07, NO INTERNAL DOMAINS): the domains no meta element drawn is in. */
const INTERNAL = "['entities', 'meta', 'ontology', 'ops']";

// REQ-2376: a query the product writes has no wildcard. The hop to a linked term names the link
// types the view keeps, all of them or some, never no type: a hop of no type reaches only the
// domains the navbar filter selects, so the query would answer less than the view drew.
describe("the hop over the term links", () => {
  const MANY: TermsGraph = {
    ...GRAPH,
    links: ["ANTONYM_OF", "DERIVED_FROM", "KIND_OF", "PART_OF", "RELATED_TO", "REPLACES"],
  };
  const hop = (q: string) => q.slice(q.indexOf("OPTIONAL MATCH (a)-[r"), q.indexOf(" RETURN"));
  const every = "ANTONYM_OF|DERIVED_FROM|KIND_OF|PART_OF|RELATED_TO|REPLACES";

  it("names every link type when the view keeps every one", () => {
    expect(hop(drawnCypher(MANY, [1, 2], [], NONE))).toBe(
      `OPTIONAL MATCH (a)-[r:${every}]->(b:Ontology:Terms) WHERE b.id IN [1, 2]`,
    );
    const walk = allHopsCypher(MANY, [7], 1, [], NONE);
    expect(hop(walk)).toContain(
      `OPTIONAL MATCH (a)-[r:${every}]->(b:Ontology:Terms) WHERE EXISTS {`,
    );
    expect(walk).toContain(`-[:${every}*0..1]-`);
  });

  it("names the kept types, never a hop of no type leaving the rest out", () => {
    expect(
      hop(
        drawnCypher(
          MANY,
          [1, 2],
          ["ANTONYM_OF", "DERIVED_FROM", "KIND_OF", "PART_OF", "REPLACES"],
          NONE,
        ),
      ),
    ).toBe(
      "OPTIONAL MATCH (a)-[r:ANTONYM_OF|DERIVED_FROM|KIND_OF|PART_OF|REPLACES]->(b:Ontology:Terms) " +
        "WHERE b.id IN [1, 2]",
    );
    expect(hop(drawnCypher(MANY, [1, 2], ["KIND_OF", "PART_OF"], NONE))).toBe(
      "OPTIONAL MATCH (a)-[r:KIND_OF|PART_OF]->(b:Ontology:Terms) WHERE b.id IN [1, 2]",
    );
  });

  it("writes no hop, walk or node without its type or label", () => {
    for (const depth of [0, 1, 3]) {
      const q = allHopsCypher(MANY, [7, 8], depth, [], { ...NONE, columns: true });
      expect(q).not.toMatch(/-\[[a-z]*\]-|-\[[a-z]*\*/);
      expect(q).not.toMatch(/\((?:t|u|b)\)/);
    }
  });
});

describe("allHopsCypher", () => {
  it("walks a focus's term links to the walk's depth, answering terms and links once", () => {
    expect(allHopsCypher(GRAPH, [7], 4, [], NONE)).toBe(
      "MATCH (t:Ontology:Terms {id: 7})-[:KIND_OF|PART_OF|RELATED_TO*0..4]-(a:Ontology:Terms) " +
        "OPTIONAL MATCH (a)-[r:KIND_OF|PART_OF|RELATED_TO]->(b:Ontology:Terms) " +
        "WHERE EXISTS { MATCH (u:Ontology:Terms {id: 7})-[:KIND_OF|PART_OF|RELATED_TO*0..4]-(b:Ontology:Terms) } " +
        "RETURN DISTINCT a, r, b",
    );
  });

  it("walks from several roots, in id order", () => {
    expect(allHopsCypher(GRAPH, [16, 15], 2, [], NONE)).toBe(
      "MATCH (t:Ontology:Terms)-[:KIND_OF|PART_OF|RELATED_TO*0..2]-(a:Ontology:Terms) " +
        "WHERE t.id IN [15, 16] " +
        "OPTIONAL MATCH (a)-[r:KIND_OF|PART_OF|RELATED_TO]->(b:Ontology:Terms) " +
        "WHERE EXISTS { MATCH (u:Ontology:Terms)-[:KIND_OF|PART_OF|RELATED_TO*0..2]-(b:Ontology:Terms) " +
        "WHERE u.id IN [15, 16] } RETURN DISTINCT a, r, b",
    );
  });

  it("keeps only the link types the view keeps", () => {
    expect(allHopsCypher(GRAPH, [7], 3, ["PART_OF", "KIND_OF", "TRANSLATION_OF"], NONE)).toBe(
      "MATCH (t:Ontology:Terms {id: 7})-[:KIND_OF|PART_OF*0..3]-(a:Ontology:Terms) " +
        "OPTIONAL MATCH (a)-[r:KIND_OF|PART_OF]->(b:Ontology:Terms) " +
        "WHERE EXISTS { MATCH (u:Ontology:Terms {id: 7})-[:KIND_OF|PART_OF*0..3]-(b:Ontology:Terms) } " +
        "RETURN DISTINCT a, r, b",
    );
  });

  it("reads the roots and the links between them at no hop (no search, no focus)", () => {
    expect(allHopsCypher(GRAPH, [2, 1], 0, [], NONE)).toBe(
      "MATCH (a:Ontology:Terms) WHERE a.id IN [1, 2] " +
        "OPTIONAL MATCH (a)-[r:KIND_OF|PART_OF|RELATED_TO]->(b:Ontology:Terms) " +
        "WHERE b.id IN [1, 2] RETURN DISTINCT a, r, b",
    );
    expect(allHopsCypher(GRAPH, [7], 0, [], NONE)).toBe(
      "MATCH (a:Ontology:Terms {id: 7}) " +
        "OPTIONAL MATCH (a)-[r:KIND_OF|PART_OF|RELATED_TO]->(b:Ontology:Terms) " +
        "WHERE b.id IN [7] RETURN DISTINCT a, r, b",
    );
  });

  it("is bounded by each Hops value the view walks, 1, 2, ... and All's depth", () => {
    for (const depth of [1, 2, 3, 9]) {
      const q = allHopsCypher(GRAPH, [7], depth, [], NONE);
      expect(q).toContain(`*0..${depth}]`);
      expect(q).not.toMatch(/\[\*\]|\*\]|\*\.\.\]/);
      expect(q).toContain("RETURN DISTINCT a, r, b");
    }
  });

  it("answers no term for a root that read none, as the view draws none", () => {
    expect(allHopsCypher(GRAPH, [], 2, [], NONE)).toBe(
      "MATCH (a:Ontology:Terms) WHERE a.id IN [] RETURN a",
    );
  });

  it("reads the roots alone when no link type the view keeps is served", () => {
    expect(allHopsCypher(GRAPH, [7], 2, ["ANTONYM_OF"], NONE)).toBe(
      "MATCH (a:Ontology:Terms {id: 7}) RETURN a",
    );
    expect(allHopsCypher({ ...GRAPH, label: "Terms", links: [] }, [2, 1], 2, [], NONE)).toBe(
      "MATCH (a:Terms) WHERE a.id IN [1, 2] RETURN a",
    );
  });

  // REQ-2136 (maintainer 2026-11-29): multiple hops to terms, individual hops to the meta
  // elements the view draws, each typed as the graph serves it.
  it("takes single typed hops from each term reached to the columns and their tables", () => {
    const columns: Shown = { ...NONE, columns: true };
    expect(allHopsCypher(GRAPH, [44], 4, ["KIND_OF"], columns)).toBe(
      "MATCH (t:Ontology:Terms {id: 44})-[:KIND_OF*0..4]-(a:Ontology:Terms) " +
        "OPTIONAL MATCH (a)-[rc:REFERENCED_BY]->(c:Meta:TableColumns)" +
        "<-[rt:TABLE_COLUMNS]-(ct:Meta:RegisteredTables) " +
        `WHERE NOT ct.domain_id IN ${INTERNAL} ` +
        "OPTIONAL MATCH (a)-[r:KIND_OF]->(b:Ontology:Terms) " +
        "WHERE EXISTS { MATCH (u:Ontology:Terms {id: 44})-[:KIND_OF*0..4]-(b:Ontology:Terms) } " +
        "RETURN DISTINCT a, r, b, rc, c, rt, ct",
    );
  });

  it("adds a class term's tables and the tables' products, in the domains kept", () => {
    const shown: Shown = { ...NONE, tables: true, products: true, within: ["sales", "hr"] };
    expect(allHopsCypher(GRAPH, [2, 1], 0, ["PART_OF"], shown)).toBe(
      "MATCH (a:Ontology:Terms) WHERE a.id IN [1, 2] " +
        "OPTIONAL MATCH (a)-[rg:GROUNDS]->(g:Meta:RegisteredTables) " +
        `WHERE NOT g.domain_id IN ${INTERNAL} AND g.domain_id IN ['hr', 'sales'] ` +
        "OPTIONAL MATCH (a)-[:GROUNDS]->(gt:Meta:RegisteredTables)-[rgp:PRODUCT]->(gp:Meta:DataProducts) " +
        `WHERE NOT gt.domain_id IN ${INTERNAL} AND gt.domain_id IN ['hr', 'sales'] ` +
        `AND NOT gp.domain_id IN ${INTERNAL} AND gp.domain_id IN ['hr', 'sales'] ` +
        "OPTIONAL MATCH (a)-[r:PART_OF]->(b:Ontology:Terms) WHERE b.id IN [1, 2] " +
        "RETURN DISTINCT a, r, b, rg, g, gt, rgp, gp",
    );
  });

  it("keeps the roots' meta elements when no link type the view keeps is served", () => {
    expect(allHopsCypher(GRAPH, [7], 2, ["ANTONYM_OF"], { ...NONE, columns: true })).toBe(
      "MATCH (a:Ontology:Terms {id: 7}) " +
        "OPTIONAL MATCH (a)-[rc:REFERENCED_BY]->(c:Meta:TableColumns)" +
        "<-[rt:TABLE_COLUMNS]-(ct:Meta:RegisteredTables) " +
        `WHERE NOT ct.domain_id IN ${INTERNAL} RETURN DISTINCT a, rc, c, rt, ct`,
    );
  });

  it("refuses a meta element the role's graph does not serve, naming it", () => {
    expect(() => allHopsCypher(GRAPH, [7], 1, [], { ...NONE, domains: true })).toThrow(
      "the role's graph serves no hop to a term's domains",
    );
  });

  // A link leaving a term at the walk's edge reaches a term a step past it: the link is read
  // only to a term the walk reached too (a second walk from the roots), never one past it.
  it("reads a link only to a term the walk reached, never one a step past its depth", () => {
    for (const depth of [1, 2, 4]) {
      const q = allHopsCypher(GRAPH, [3, 9], depth, ["KIND_OF"], NONE);
      expect(q).toContain(
        "OPTIONAL MATCH (a)-[r:KIND_OF]->(b:Ontology:Terms) WHERE EXISTS { " +
          `MATCH (u:Ontology:Terms)-[:KIND_OF*0..${depth}]-(b:Ontology:Terms) WHERE u.id IN [3, 9] }`,
      );
    }
  });

  // The view keeps a walked term only in the domains it keeps, an enterprise-wide one in every
  // domain (ontologyData's termKept): so does its Cypher, for the terms reached and the far end
  // of each link alike.
  it("keeps the walked terms in the domains the view keeps", () => {
    const within: Shown = { ...NONE, within: ["sales", "hr", "sales"] };
    const kept = (v: string) =>
      `(${v}.term_domains CONTAINS '|hr|' OR ${v}.term_domains CONTAINS '|sales|' ` +
      `OR ${v}.term_domains CONTAINS '|*|')`;
    expect(allHopsCypher(GRAPH, [7], 2, ["KIND_OF"], within)).toBe(
      "MATCH (t:Ontology:Terms {id: 7})-[:KIND_OF*0..2]-(a:Ontology:Terms) " +
        `WHERE ${kept("a")} ` +
        "OPTIONAL MATCH (a)-[r:KIND_OF]->(b:Ontology:Terms) WHERE EXISTS { " +
        `MATCH (u:Ontology:Terms {id: 7})-[:KIND_OF*0..2]-(b:Ontology:Terms) WHERE ${kept("b")} } ` +
        "RETURN DISTINCT a, r, b",
    );
    expect(allHopsCypher(GRAPH, [2, 1], 1, ["KIND_OF"], within)).toBe(
      "MATCH (t:Ontology:Terms)-[:KIND_OF*0..1]-(a:Ontology:Terms) " +
        `WHERE t.id IN [1, 2] AND ${kept("a")} ` +
        "OPTIONAL MATCH (a)-[r:KIND_OF]->(b:Ontology:Terms) WHERE EXISTS { " +
        `MATCH (u:Ontology:Terms)-[:KIND_OF*0..1]-(b:Ontology:Terms) WHERE u.id IN [1, 2] AND ${kept("b")} } ` +
        "RETURN DISTINCT a, r, b",
    );
    // With no domain kept, every term the walk reaches.
    expect(allHopsCypher(GRAPH, [7], 2, ["KIND_OF"], NONE)).not.toContain("term_domains");
  });

  it("refuses a depth that is not a whole number of hops", () => {
    expect(() => allHopsCypher(GRAPH, [7], Infinity, [], NONE)).toThrow(/whole number/);
    expect(() => allHopsCypher(GRAPH, [7], -1, [], NONE)).toThrow(/whole number/);
  });
});

describe("drawnCypher", () => {
  it("reads the terms a focus draws and the links between them", () => {
    expect(drawnCypher(GRAPH, [4, 1, 2, 1], ["RELATED_TO", "KIND_OF"], NONE)).toBe(
      "MATCH (a:Ontology:Terms) WHERE a.id IN [1, 2, 4] " +
        "OPTIONAL MATCH (a)-[r:KIND_OF|RELATED_TO]->(b:Ontology:Terms) WHERE b.id IN [1, 2, 4] " +
        "RETURN a, r, b",
    );
  });

  it("reads the terms alone when the view keeps no link type served", () => {
    expect(drawnCypher(GRAPH, [3], ["ANTONYM_OF"], NONE)).toBe(
      "MATCH (a:Ontology:Terms) WHERE a.id IN [3] RETURN a",
    );
  });
});

describe("termsCypherGraph", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("takes the terms' label and the term edges junction's types from the server", async () => {
    const fetchMock = vi.fn(async () => ({
      ok: true,
      json: async () => ({
        node_labels: [
          { label: "Meta:TableColumns", table_id: 9, properties: ["columnKey", "domainId"] },
          { label: "Meta:RegisteredTables", table_id: 8, properties: ["id", "domainId"] },
          { label: "Meta:DataProducts", table_id: 7, properties: ["id", "domainId"] },
          { label: "Ontology:Terms", table_id: 41, properties: ["id", "termDomains"] },
          // A label the view draws nothing of: its properties are not the graph's.
          { label: "Sales:Orders", table_id: 3, properties: ["id"] },
        ],
        relationship_types: [
          {
            type: "RELATED_TO",
            source: "Ontology:Terms",
            target: "Ontology:Terms",
            junction_table_name: "_term_edges",
          },
          {
            type: "KIND_OF",
            source: "Ontology:Terms",
            target: "Ontology:Terms",
            junction_table_name: "_term_edges",
          },
          // A term's columns: grounding, not a link the walk takes.
          {
            type: "REFERENCED_BY",
            source: "Ontology:Terms",
            target: "Meta:TableColumns",
            junction_table_name: "_term_refs",
          },
          // Term to term by a key, not a row of the term edges junction.
          {
            type: "REPLACED_BY",
            source: "Ontology:Terms",
            target: "Ontology:Terms",
            junction_table_name: null,
          },
          {
            type: "TABLE_COLUMNS",
            source: "Meta:RegisteredTables",
            target: "Meta:TableColumns",
            junction_table_name: null,
          },
          {
            type: "GROUNDS",
            source: "Ontology:Terms",
            target: "Meta:RegisteredTables",
            junction_table_name: null,
          },
          {
            type: "PRODUCT",
            source: "Meta:RegisteredTables",
            target: "Meta:DataProducts",
            junction_table_name: "data_product_tables",
          },
          // A product's tables: the other way through the same junction.
          {
            type: "MEMBER_TABLES",
            source: "Meta:DataProducts",
            target: "Meta:RegisteredTables",
            junction_table_name: "data_product_tables",
          },
        ],
      }),
    }));
    vi.stubGlobal("fetch", fetchMock);
    // The domains table is not one the role reads: no hop to a term's domains.
    expect(await termsCypherGraph("analyst")).toEqual({
      label: "Ontology:Terms",
      links: ["KIND_OF", "RELATED_TO"],
      columns: { type: "REFERENCED_BY", label: "Meta:TableColumns" },
      columnTable: { type: "TABLE_COLUMNS", label: "Meta:RegisteredTables" },
      tables: { type: "GROUNDS", label: "Meta:RegisteredTables" },
      products: { type: "PRODUCT", label: "Meta:DataProducts" },
      domains: null,
      properties: {
        "Meta:TableColumns": ["columnKey", "domainId"],
        "Meta:RegisteredTables": ["id", "domainId"],
        "Meta:DataProducts": ["id", "domainId"],
        "Ontology:Terms": ["id", "termDomains"],
      },
    });
    expect(fetchMock).toHaveBeenCalledWith("/data/graph-schema", {
      headers: { "X-Provisa-Role": "analyst" },
    });
  });
});

// A column is read by the property its label serves it under, which the deployment's naming
// convention spells: under camelCase, domainId and termDomains. A condition on the column's own
// name (g.domain_id) is null in Cypher, so every grounding was dropped, and the SPARQL export
// refused the read ("M__RegisteredTables has no property domain_id", nightly 2026-12-09).
describe("a condition on a meta element's domain", () => {
  const CAMEL: TermsGraph = {
    ...GRAPH,
    properties: {
      "Ontology:Terms": ["id", "name", "termDomains"],
      "Meta:TableColumns": ["columnKey", "domainId"],
      "Meta:RegisteredTables": ["id", "domainId", "tableName"],
      "Meta:DataProducts": ["id", "domainId", "name"],
    },
  };

  it("reads each end's domain by the property its label serves", () => {
    const shown: Shown = { ...NONE, tables: true, columns: true, products: true, within: ["hr"] };
    const q = allHopsCypher(CAMEL, [2, 1], 1, ["PART_OF"], shown);
    for (const v of ["ct", "pt", "p", "g", "gt", "gp"]) {
      expect(q).toContain(`NOT ${v}.domainId IN ${INTERNAL}`);
      expect(q).toContain(`${v}.domainId IN ['hr']`);
    }
    expect(q).toContain("a.termDomains CONTAINS '|hr|'");
    expect(q).not.toContain("domain_id");
    expect(q).not.toContain("term_domains");
  });

  it("refuses a label that serves no such property", () => {
    const bare: TermsGraph = {
      ...CAMEL,
      properties: { ...CAMEL.properties, "Meta:RegisteredTables": ["id"] },
    };
    expect(() => drawnCypher(bare, [1], [], { ...NONE, tables: true })).toThrow(
      "Meta:RegisteredTables serves 0 properties for domain_id, not one",
    );
  });
});

// The meta and ontology tables' graph as the server serves it to a role reading them all (the
// seeded relationships, test_cypher_meta_relationships' label map): with the constant link every
// row of a table has to its own registration (HAS_TABLE, REQ-2135), which from a term reaches the
// registered tables beside a class term's GROUNDS.
const SERVED = WALKS.graphSchema;

// Maintainer 2026-11-29: the term graph with every layer on (Ontology, Domains, Data, Columns) at
// Hops 1 offered no Cypher and no SPARQL.
describe("every layer, from the graph the server serves", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("has a hop for each layer, the constant link to a table's registration none", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => ({ ok: true, json: async () => SERVED })),
    );
    expect(await termsCypherGraph("analyst")).toEqual(WALKS.graph);
  });

  it("writes Hops 1 with every layer as the walk the view draws", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => ({ ok: true, json: async () => SERVED })),
    );
    const w = WALKS.walks.find((x) => x.name === "Hops 1 from one root, every layer")!;
    expect(
      allHopsCypher(await termsCypherGraph("analyst"), w.roots, w.depth, w.edgeTypes, w.shown),
    ).toBe(w.cypher);
  });
});

// REQ-2136: the walks the server's SPARQL export is proven equivalent on
// (tests/unit/test_sparql_export_walks.py) are the writer's own text.
describe("the walks the SPARQL export is proven on", () => {
  it.each(WALKS.walks.map((w) => [w.name, w] as const))("%s is what the view writes", (_n, w) => {
    const written =
      w.writer === "drawn"
        ? drawnCypher(WALKS.graph, w.roots, w.edgeTypes, w.shown)
        : allHopsCypher(WALKS.graph, w.roots, w.depth, w.edgeTypes, w.shown);
    expect(written).toBe(w.cypher);
  });
});

/** The rows the view's read answers for ``terms`` under ``shown`` and ``edgeTypes``, from the
 * fixture's data (ontologyData's TermRow): what termSelection reads of each term. */
function termRows(terms: number[], shown: Shown, edgeTypes: string[]): TermRow[] {
  const d = WALKS.data;
  const inDomain = (domain: string) => shown.within.length === 0 || shown.within.includes(domain);
  const products = (table: number) =>
    shown.products
      ? d.products
          .filter((p) => (p[3] as number[]).includes(table))
          .map((p) => ({
            dataProduct: { id: p[0] as string, name: p[1] as string, domainId: p[2] as string },
          }))
      : [];
  const tableOf = (id: number) => d.tables.find((t) => t[0] === id)!;
  // A table's parameters and whether it is a view passing its columns through, as the view reads
  // them (tableParameters.ts, tableViews.ts).
  const marks = (t: (typeof d.tables)[number]) => ({
    tableColumns: t[4] ? [{ columnKey: `${t[0]}:_nf_id`, parameterOpaque: true }] : [],
    sourceId: t[6] ? DERIVED_SOURCE_ID : "erp",
    passesThrough: t[5] as boolean,
  });
  return terms.map((id) => ({
    id,
    name: d.terms.find((t) => t[0] === id)![1] as string,
    definition: null,
    refCount: d.refs.filter((r) => r[0] === id).length,
    deprecated: false,
    retired: false,
    status: "approved",
    grounding: "grounded",
    edgesOut: d.edges
      .map((e, i) => ({
        id: i + 1,
        fromTermId: e[0] as number,
        toTermId: e[1] as number,
        relType: e[2] as string,
      }))
      .filter(
        (e) => e.fromTermId === id && (edgeTypes.length === 0 || edgeTypes.includes(e.relType)),
      ),
    ...(shown.domains
      ? {
          domains: d.termDomains
            .filter((x) => x[0] === id && inDomain(x[1] as string))
            .map((x) => ({ domainId: x[1] as string })),
        }
      : {}),
    ...(shown.tables
      ? {
          tables: d.tables
            .filter((t) => t[3] === id && inDomain(t[2] as string))
            .map((t) => ({
              id: t[0] as number,
              tableName: t[1] as string,
              domainId: t[2] as string,
              dataProductTables: products(t[0] as number),
              ...marks(t),
            })),
        }
      : {}),
    ...(shown.columns
      ? {
          refs: d.refs
            .filter((r) => r[0] === id)
            .map((r) => {
              const [table, column] = (r[1] as string).split(":");
              const t = tableOf(Number(table));
              return {
                columnKey: r[1] as string,
                columnName: column,
                tableId: t[0] as number,
                tableName: t[1] as string,
                domainId: t[2] as string,
                column: {
                  passesThrough: d.columns.find((c) => `${c[0]}:${c[1]}` === r[1])![2] as boolean,
                },
                registeredTable: {
                  id: t[0] as number,
                  dataProductTables: products(t[0] as number),
                  ...marks(t),
                },
              };
            })
            .filter((r) => inDomain(r.domainId)),
        }
      : {}),
  })) as unknown as TermRow[];
}

// REQ-2136: the nodes and edges the server's test reads with each walk's Cypher
// (tests/unit/test_sparql_export_walks.py) are the ones the view draws from the same rows.
describe("the nodes and edges a walk's Cypher reads", () => {
  const drawnWalks = WALKS.walks.filter(
    (w): w is (typeof WALKS.walks)[number] & { nodes: string[]; edges: string[][] } => "nodes" in w,
  );
  it.each(drawnWalks.map((w) => [w.name, w] as const))("%s are what the view draws", (_n, w) => {
    const terms = w.nodes.filter((n) => n.startsWith("term:")).map((n) => Number(n.slice(5)));
    const rows = termRows(terms, w.shown, w.edgeTypes);
    // As the graph draws it: by its Include options, a centre always kept (REQ-2174).
    const { parameterized, views, centres } = w.shown.include;
    const keep = new Set<string>(centres);
    const read = glossaryGraph(rows, termEdges(rows));
    const params = parameterized ? read : withoutParameterized(read, keep).graph;
    const g = views ? params : withoutViews(params, keep).graph;
    expect(g.nodes.map((n) => n.id).sort()).toEqual([...w.nodes].sort());
    const pair = (a: string, b: string) => [a, b].sort().join(" ");
    expect([...new Set(g.edges.map((e) => pair(e.a, e.b)))].sort()).toEqual(
      [...new Set(w.edges.map(([a, b]) => pair(a, b)))].sort(),
    );
  });
});

describe("cypherAsSparql", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("asks the server to write the Cypher as SPARQL, as the role", async () => {
    const fetchMock = vi.fn(async () => ({
      ok: true,
      json: async () => ({ sparql: "SELECT ?a WHERE { ?a a <x> }", sparql_error: null }),
    }));
    vi.stubGlobal("fetch", fetchMock);
    expect(await cypherAsSparql("analyst", "MATCH (a:T) RETURN a")).toEqual({
      sparql: "SELECT ?a WHERE { ?a a <x> }",
      error: null,
    });
    expect(fetchMock).toHaveBeenCalledWith("/data/sparql/of-cypher", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Provisa-Role": "analyst" },
      body: JSON.stringify({ cypher: "MATCH (a:T) RETURN a" }),
    });
  });

  it("says why a read has no SPARQL, and fails on a failed request", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => ({
        ok: true,
        json: async () => ({ sparql: null, sparql_error: "UNION" }),
      })),
    );
    expect(await cypherAsSparql("analyst", "x")).toEqual({ sparql: null, error: "UNION" });
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => ({ ok: false, status: 503, text: async () => "no schema" })),
    );
    await expect(cypherAsSparql("analyst", "x")).rejects.toThrow("HTTP 503: no schema");
  });
});
