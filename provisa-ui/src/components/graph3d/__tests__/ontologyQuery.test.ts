// Copyright (c) 2026 Kenneth Stott
// Canary: 2680046b-6ba9-4efe-adb0-e38e587c2fc9
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2136: the Ontology View's one query. Its layers are what it selects and its domain, edge type
// and status filters are its where, so the query run returns what the view draws.

import { describe, expect, it } from "vitest";
import {
  RoleSchema,
  rootKey,
  type GraphqlType,
  type Introspection,
  type MetaReader,
} from "../../../api/metaGraph";
import {
  ontologyCountQuery,
  ontologyGraph,
  ontologyHopQuery,
  ontologyQuery,
  termEdges,
  termLevels,
  type OntologyRows,
  type TermRow,
} from "../ontologyData";
import { readOntology } from "../ontologyRead";
import type { LayerId, QueryScope } from "../graphModel";
import { searchItems } from "../../../lib/searchItems";

const scalar: GraphqlType = { kind: "SCALAR", name: "String" };
const list = (name: string): GraphqlType => ({
  kind: "LIST",
  name: null,
  ofType: { kind: "NON_NULL", name: null, ofType: { kind: "OBJECT", name } },
});
const one = (name: string): GraphqlType => ({ kind: "OBJECT", name });
const type = (name: string, fields: Record<string, GraphqlType>) => ({
  name,
  fields: Object.entries(fields).map(([n, t]) => ({ name: n, type: t })),
});

/** The glossary's meta views as the compiler names them: domain alias "m", camelCase columns. */
function reader(): MetaReader {
  const raw: Introspection = {
    __schema: {
      queryType: { name: "Query" },
      types: [
        type("Query", {
          on_terms: list("ON_Terms"),
          on_termEdges: list("ON_TermEdges"),
          m__dataProducts: list("M__DataProducts"),
          m__registeredTables: list("M__RegisteredTables"),
          m__tableColumns: list("M__TableColumns"),
        }),
        type("ON_Terms", {
          id: scalar,
          name: scalar,
          definition: scalar,
          isAbstract: scalar,
          deprecated: scalar,
          retired: scalar,
          status: scalar,
          grounding: scalar,
          termDomains: scalar,
          identityGap: scalar,
          domains: list("ON_Domains"),
          refs: list("ON_TermRefs"),
          edgesOut: list("ON_TermEdges"),
          edgesIn: list("ON_TermEdges"),
          tables: list("M__RegisteredTables"),
        }),
        type("ON_Domains", { domainId: scalar }),
        type("ON_TermRefs", {
          termId: scalar,
          columnKey: scalar,
          columnName: scalar,
          tableId: scalar,
          tableName: scalar,
          domainId: scalar,
          registeredTable: one("M__RegisteredTables"),
        }),
        type("M__RegisteredTables", {
          id: scalar,
          domainId: scalar,
          tableName: scalar,
          dataProductTables: list("M__DataProductTables"),
          tableColumns: list("M__TableColumns"),
          sourceRelationships: list("M__Relationships"),
        }),
        type("M__Relationships", { id: scalar, cypherType: scalar, targetTableId: scalar }),
        type("M__TableColumns", {
          columnName: scalar,
          columnKey: scalar,
          glossaryRef: list("ON_TermRefs"),
        }),
        type("ON_TermEdges", {
          id: scalar,
          fromTermId: scalar,
          toTermId: scalar,
          relType: scalar,
          sourceTerm: one("ON_Terms"),
          targetTerm: one("ON_Terms"),
        }),
        type("M__DataProducts", {
          id: scalar,
          name: scalar,
          domainId: scalar,
          dataProductTables: list("M__DataProductTables"),
        }),
        type("M__DataProductTables", {
          productId: scalar,
          dataProduct: one("M__DataProducts"),
          registeredTable: one("M__RegisteredTables"),
        }),
      ],
    },
  };
  return {
    schema: new RoleSchema(raw),
    roots: new Map([
      [rootKey("ontology", "_terms"), "on_terms"],
      [rootKey("ontology", "_term_edges"), "on_termEdges"],
      [rootKey("meta", "data_products"), "m__dataProducts"],
      [rootKey("meta", "registered_tables"), "m__registeredTables"],
      [rootKey("meta", "table_columns"), "m__tableColumns"],
    ]),
  };
}

const scope = (layers: LayerId[], over: Partial<QueryScope> = {}): QueryScope => ({
  layers: new Set(layers),
  domains: [],
  edgeTypes: [],
  hiddenStatuses: [],
  orphans: true,
  search: [],
  tags: [],
  sensitivities: [],
  focus: null,
  depth: 2,
  ...over,
});
const squash = (q: string | null) => (q ?? "").replace(/\s+/g, " ");
// REQ-2143 (amended 2026-12-07, NO INTERNAL DOMAINS): what is drawn beside the terms is never of an
// internal domain, and is in the domains chosen.
const NOT_INTERNAL = '{ _not: { domainId: { in: ["entities","meta","ontology","ops"] } } }';
const drawnIn = (domains: string[]) =>
  domains.length === 0
    ? NOT_INTERNAL
    : `{ _and: [${NOT_INTERNAL}, { domainId: { in: ${JSON.stringify(domains)} } }] }`;
// A selection of ``rel``, narrowed by a where or not.
const sel = (rel: string) => new RegExp(`\\b${rel}(?:\\(where: [^)]*\\))? \\{`, "g");

describe("the Ontology View's query", () => {
  it("is one query with one root: the terms, each with the edges leaving it under Ontology", () => {
    const q = squash(ontologyQuery(reader(), scope(["ontology", "domains", "columns"])));
    expect(q.startsWith("query Ontology {")).toBe(true);
    expect(q).toContain("_terms: on_terms {");
    expect(q).toContain("edgesOut { id fromTermId toTermId relType targetTerm { id } }");
    // One root: the edges are the terms', not a root of their own.
    expect(q).not.toContain("on_termEdges");
    expect(q.match(/\b(?:m__|on_)\w+/g)).toEqual(["on_terms"]);
    expect(squash(ontologyQuery(reader(), scope(["columns"])))).not.toContain("edgesOut {");
    expect(q).toContain(`domains(where: ${NOT_INTERNAL}) { domainId }`);
    expect(q).toContain(`refs(where: ${NOT_INTERNAL}) {`);
    // Data off: a column's product is read for its look alone, and no products are read.
    expect(q).toContain("dataProduct { id }");
    expect(q).not.toContain("data_products");
  });

  it("reads whether each term's tables are all declared one entity", () => {
    const q = squash(ontologyQuery(reader(), scope(["ontology"])));
    expect(q).toContain("identityGap");
  });

  it("selects only what its layers draw", () => {
    const q = squash(ontologyQuery(reader(), scope(["ontology"])));
    expect(q).not.toContain("domains:");
    expect(q).not.toContain("refs:");
    // REQ-2130 (amended 2026-10-29): Data names the product of each table a term reaches -- a
    // column's, and a class term's -- and reads no product, table or column apart.
    const data = squash(ontologyQuery(reader(), scope(["ontology", "data", "columns"])));
    expect(data.match(/dataProduct \{ id name domainId \}/g)).toHaveLength(2);
    expect(data).not.toContain("data_products");
    expect(data).not.toContain("glossary_ref");
    // No relationship between tables is read: those are the ERD's.
    expect(data).not.toContain("source_relationships");
  });

  it("leaves the hidden statuses out in its where", () => {
    const q = squash(ontologyQuery(reader(), scope(["ontology"], { hiddenStatuses: ["retired"] })));
    // REQ-1387: by the status a person set.
    expect(q).toContain('on_terms(where: { status: { in: ["approved","draft","deprecated"] } })');
    const two = squash(
      ontologyQuery(reader(), scope(["ontology"], { hiddenStatuses: ["retired", "draft"] })),
    );
    expect(two).toContain(
      'on_terms(where: { _and: [{ status: { in: ["approved","draft","deprecated"] } }, { status: { in: ["approved","deprecated","retired"] } }] })',
    );
  });

  it("keeps the chosen domains, and the enterprise-wide terms, in its where", () => {
    const q = squash(
      ontologyQuery(reader(), scope(["ontology", "domains", "columns"], { domains: ["sales"] })),
    );
    expect(q).toContain(
      'on_terms(where: { _or: [{ termDomains: { like: "%|sales|%" } }, { termDomains: { like: "%|*|%" } }] })',
    );
    expect(q).toContain(`domains(where: ${drawnIn(["sales", "*"])})`);
    expect(q).toContain(`refs(where: ${drawnIn(["sales"])})`);
  });

  it("keeps the chosen edge types in its where, of the term edges", () => {
    const q = squash(
      ontologyQuery(
        reader(),
        scope(["ontology", "columns"], { edgeTypes: ["KIND_OF", "PART_OF"] }),
      ),
    );
    expect(q).toContain('edgesOut(where: { relType: { in: ["KIND_OF","PART_OF"] } })');
    expect(q).not.toContain("sourceRelationships");
  });

  it("keeps, with Orphans off, the terms with an edge kept to a term kept or a column they are", () => {
    const q = squash(
      ontologyQuery(
        reader(),
        scope(["ontology", "columns"], {
          orphans: false,
          edgeTypes: ["KIND_OF"],
          hiddenStatuses: ["retired"],
        }),
      ),
    );
    const kept = '{ status: { in: ["approved","draft","deprecated"] } }';
    expect(q).toContain(
      `on_terms(where: { _and: [${kept}, { _or: [` +
        `{ edgesOut: { _and: [{ relType: { in: ["KIND_OF"] } }, { targetTerm: ${kept} }] } }, ` +
        `{ edgesIn: { _and: [{ relType: { in: ["KIND_OF"] } }, { sourceTerm: ${kept} }] } }, ` +
        `{ tables: ${NOT_INTERNAL} }, { refs: ${NOT_INTERNAL} }] }] })`,
    );
    // With no layer drawing a relationship every term is an orphan: none is kept.
    const none = squash(ontologyQuery(reader(), scope(["data"], { orphans: false })));
    expect(none).toContain("on_terms(where: { _or: [] })");
  });

  it("keeps, with Orphans off and Domains drawn, a term in a domain kept, as it is drawn linked to it", () => {
    // A draft named for a column is in its table's domain (term_domains), whatever else is drawn.
    const q = squash(ontologyQuery(reader(), scope(["ontology", "domains"], { orphans: false })));
    expect(q).toContain(`{ domains: ${NOT_INTERNAL} }`);
    const narrowed = squash(
      ontologyQuery(reader(), scope(["ontology", "domains"], { orphans: false, domains: ["x"] })),
    );
    expect(narrowed).toContain(`{ domains: ${drawnIn(["x", "*"])} }`);
  });

  it("reads the tables a class term grounds with the ontology, in the domains kept", () => {
    const q = squash(ontologyQuery(reader(), scope(["ontology"], { domains: ["sales"] })));
    expect(q).toContain(`tables(where: ${drawnIn(["sales"])}) { id tableName domainId }`);
    expect(squash(ontologyQuery(reader(), scope(["domains"])))).not.toContain("tables:");
    // A class term is no orphan: its table is a relationship drawn.
    const orphans = squash(ontologyQuery(reader(), scope(["ontology"], { orphans: false })));
    expect(orphans).toContain(`{ tables: ${NOT_INTERNAL} }`);
  });

  it("is null when the role cannot read the glossary", () => {
    const m = reader();
    m.roots.delete(rootKey("ontology", "_terms"));
    expect(ontologyQuery(m, scope(["ontology"]))).toBeNull();
  });
});

describe("REQ-2143: the Ontology View's query under a search", () => {
  const searched = (query: string, over: Partial<QueryScope> = {}) =>
    squash(
      ontologyQuery(
        reader(),
        scope(["ontology", "domains", "columns"], { search: searchItems(query), ...over }),
      ),
    );

  it("reads at its root the terms holding every item, by name or definition, any case", () => {
    // The matches alone: All's root, its hops walked (a fixed hop count reaches out from them).
    const matches = (query: string) => searched(query, { depth: Infinity });
    expect(matches('cust "lost order"')).toContain(
      "on_terms(where: { _and: [" +
        '{ _or: [{ name: { ilike: "%cust%" } }, { definition: { ilike: "%cust%" } }] }, ' +
        '{ _or: [{ name: { ilike: "%lost order%" } }, { definition: { ilike: "%lost order%" } }] }' +
        "] })",
    );
    // or joins the items either side of it: a term holding either.
    expect(matches('cust OR "lost order"')).toContain(
      "on_terms(where: { _or: [" +
        '{ name: { ilike: "%cust%" } }, { definition: { ilike: "%cust%" } }, ' +
        '{ name: { ilike: "%lost order%" } }, { definition: { ilike: "%lost order%" } }] })',
    );
    // An item with a leading - is in neither: a term with no definition is not found in it.
    expect(searched("-cust")).toContain(
      "{ _not: { _or: [" +
        '{ name: { ilike: "%cust%" } }, ' +
        '{ _and: [{ definition: { is_null: false } }, { definition: { ilike: "%cust%" } }] }' +
        "] } }",
    );
    // A pattern's own wildcards are the text's: 50% matches "50%", not "50" and anything.
    expect(searched("50%_x")).toContain('{ name: { ilike: "%50\\\\%\\\\_x%" } }');
  });

  it("reads each match's neighbourhood both ways, each hop's terms with their grounding", () => {
    // REQ-2174 (amended 2026-11-27): a search's two hops are its root's where -- the terms two
    // steps or fewer from a match, either way -- each term read once, its edges' ends by id.
    const q = searched("cust");
    expect(q.match(sel("refs"))).toHaveLength(1);
    expect(q.match(sel("domains"))).toHaveLength(1);
    expect(q).toContain("edgesIn");
    expect(q).not.toContain("sourceTerm { id name");
    expect(q).not.toContain("targetTerm { id name");
    expect(q).toContain("sourceTerm { id }");
    expect(q).toContain("targetTerm { id }");
    // Two steps of reach name the match 2^3 - 1 times: itself, and each way twice over.
    expect(q.match(/\{ name: \{ ilike: "%cust%" \} \}/g)).toHaveLength(7);
    expect(q).toContain("edgesIn: { sourceTerm: { _or: [");
    expect(q).toContain("edgesOut: { targetTerm: { _or: [");
    // All's walk past its root reads each hop's terms with what they touch (REQ-2174, amended
    // 2026-11-12: a term drawn brings its grounding).
    const s = scope(["ontology", "domains", "columns"], {
      search: searchItems("cust"),
      depth: Infinity,
    });
    const hop = (n: number) => squash(ontologyHopQuery(reader(), s, n, [3, 4]));
    expect(hop(1)).toContain("on_terms(where: { id: { in: [3,4] } })");
    expect(hop(1).match(sel("refs"))).toHaveLength(1);
    expect(hop(2).match(sel("domains"))).toHaveLength(1);
    expect(hop(2)).toContain("edgesIn");
    // A fixed hop count is never walked.
    expect(() => ontologyHopQuery(reader(), { ...s, depth: 2 }, 1, [3, 4])).toThrow(
      /read by its reach filter/,
    );
    // Without a search: one level, the edges' ends by id, and no edges read the other way.
    const flat = squash(ontologyQuery(reader(), scope(["ontology", "domains", "columns"])));
    expect(flat.match(sel("refs"))).toHaveLength(1);
    expect(flat).not.toContain("edgesIn");
  });

  it("counts what its read would read, by id with each term's domains", () => {
    const q = squash(
      ontologyCountQuery(reader(), scope(["ontology"], { search: searchItems("cust") })),
    );
    expect(q).toContain("query OntologyCount");
    expect(q).toContain('{ name: { ilike: "%cust%" } }');
    expect(q).toContain(`{ id domains(where: ${NOT_INTERNAL}) { domainId } }`);
  });
});

describe("REQ-2174: a focus's hops, read as steps across the term links", () => {
  const focused = (focus: string, depth: number) =>
    squash(
      ontologyQuery(
        reader(),
        scope(["ontology", "columns", "data"], {
          focus,
          depth,
          ...(focus.startsWith("p:") ? { products: true } : {}),
        }),
      ),
    );
  // Each term read in full (with what it touches) is one refs selection.
  const fullTerms = (q: string) => q.match(sel("refs"))?.length ?? 0;
  // How many hops the root's where reaches: each step names the focus once more and twice over
  // either way, 2^(depth + 1) - 1 times; ``per``, how often the focus names ``seed``.
  const reach = (q: string, seed: string, per = 1) =>
    Math.log2((q.split(seed).length - 1) / per + 1) - 1;

  it("counts a term's hops from the term: each hop a step", () => {
    for (const depth of [1, 2, 3, 4, Infinity])
      expect(termLevels({ search: [], focus: "term:7", depth })).toBe(depth);
    expect(termLevels({ search: searchItems("cust"), focus: null, depth: 2 })).toBe(2);
    expect(termLevels({ search: [], focus: null, depth: 2 })).toBe(0);
  });

  it("counts a product's hops from its own terms: each hop a step across the links", () => {
    // REQ-2174 (amended 2026-11-12): its tables, their columns and the terms grounded on them come
    // with the product at no hop.
    expect(
      [1, 2, 3, 4, Infinity].map((depth) => termLevels({ search: [], focus: "p:c360", depth })),
    ).toEqual([1, 2, 3, 4, Infinity]);
  });

  it("reaches a product's hops from its own terms, its root alone at All", () => {
    // REQ-2174 (amended 2026-11-27): its tables, columns and terms are the product's own terms,
    // the seed; each hop one more step either way in the root's where, each term read once.
    const seed = 'productId: { eq: "c360" }';
    for (const depth of [1, 2, 3]) {
      const q = focused("p:c360", depth);
      expect(fullTerms(q)).toBe(1);
      // Named twice in its focus: its columns' terms, its tables' class terms.
      expect(reach(q, seed, 2)).toBe(depth);
    }
    // All's root is read alone, its hops walked.
    const all = focused("p:c360", Infinity);
    expect(fullTerms(all)).toBe(1);
    expect(reach(all, seed, 2)).toBe(0);
    expect(all).toContain("targetTerm { id }");
  });

  it("reaches a product's first hop by one step across the links, both ways", () => {
    const q = focused("p:c360", 1);
    expect(q).toContain("edgesIn: { sourceTerm: {");
    expect(q).toContain("edgesOut: { targetTerm: {");
    expect(q).toContain("sourceTerm { id }");
    expect(q).toContain("targetTerm { id }");
  });

  it("reads a term's graph in one query, each term once, a step of reach for each hop", () => {
    for (const depth of [1, 2, 3, 4]) {
      const q = focused("term:7", depth);
      expect(fullTerms(q)).toBe(1);
      expect(reach(q, "{ id: { eq: 7 } }")).toBe(depth);
    }
    // One root field, whatever the depth.
    const four = ontologyQuery(
      reader(),
      scope(["ontology", "columns", "data"], { focus: "term:7", depth: 4 }),
    ) as string;
    expect(four.split("\n").filter((l) => /^ {2}\w/.test(l))).toHaveLength(1);
  });
});

describe("REQ-416: the query's answer keeps GraphQL's names", () => {
  it("selects each field under the schema's own name, and the graph reads its answer by it", () => {
    const q = ontologyQuery(reader(), scope(["ontology", "domains", "columns"])) as string;
    const selections = q.split("\n").slice(1, -1);
    // Only the root field is answered under a name of its own: its name carries its domain's alias.
    expect(selections.filter((l) => /^\s*\w+: \w+/.test(l))).toEqual(["  _terms: on_terms {"]);
    expect(q).toContain("identityGap");
    expect(q).toContain("fromTermId");
    expect(q).not.toMatch(/\b(identity_gap|from_term_id): /);

    const answer = (id: number, over: Partial<TermRow>): TermRow => ({
      id,
      name: `t${id}`,
      definition: null,
      refCount: 0,
      deprecated: false,
      retired: false,
      status: "approved",
      grounding: "grounded",
      ...over,
    });
    const g = ontologyGraph({
      _terms: [
        answer(1, {
          domains: [{ domainId: "sales" }],
          edgesOut: [
            { id: 5, fromTermId: 1, toTermId: 2, relType: "KIND_OF", targetTerm: { id: 2 } },
          ],
        }),
        answer(2, {}),
      ],
    });
    expect(g.nodes.map((n) => n.id)).toEqual(["d:sales", "term:1", "term:2"]);
    expect(g.edges.map((e) => e.id)).toContain("term_edge:term:1>term:2:KIND_OF");
  });
});

describe("REQ-2143, REQ-2174 (amended 2026-11-26): All's neighbourhood walked a hop at a time", () => {
  const term = (id: number, over: Partial<TermRow> = {}): TermRow => ({
    id,
    name: `t${id}`,
    definition: null,
    refCount: 0,
    deprecated: false,
    retired: false,
    status: "approved",
    grounding: "grounded",
    ...over,
  });
  const link = (id: number, from: number, to: number) => ({
    id,
    fromTermId: from,
    toTermId: to,
    relType: "PART_OF",
  });

  it("holds each term once, reads no term twice, and each edge once", async () => {
    // 1 matched; 2 a hop off (and linked back to 1); 3 two hops off; 9 an end the role cannot read.
    const answers: Record<string, OntologyRows> = {
      Ontology: {
        _terms: [
          term(1, {
            refs: [],
            edgesOut: [{ ...link(8, 1, 2), targetTerm: { id: 2 } }],
            edgesIn: [
              { ...link(7, 2, 1), sourceTerm: { id: 2 } },
              { ...link(6, 9, 1), sourceTerm: null },
            ],
          }),
        ],
      },
      OntologyHop1: {
        _terms: [
          term(2, {
            refs: [],
            edgesOut: [
              { ...link(7, 2, 1), targetTerm: { id: 1 } },
              { ...link(9, 2, 3), targetTerm: { id: 3 } },
            ],
            edgesIn: [{ ...link(8, 1, 2), sourceTerm: { id: 1 } }],
          }),
        ],
      },
      OntologyHop2: {
        _terms: [term(3, { edgesIn: [{ ...link(9, 2, 3), sourceTerm: { id: 2 } }] })],
      },
    };
    const sent: string[] = [];
    const got = await readOntology(
      reader(),
      scope(["ontology", "columns"], { search: searchItems("t1"), depth: Infinity }),
      async (q) => {
        sent.push(q);
        return answers[/^query (\w+)/.exec(q)![1]];
      },
    );
    expect(sent).toHaveLength(3);
    expect(squash(sent[1])).toContain("{ id: { in: [2] } }");
    // 1 is read, so 2's link back to it reaches nothing new.
    expect(squash(sent[2])).toContain("{ id: { in: [3] } }");
    expect(got.queries).toEqual(sent);
    const terms = got.rows._terms!;
    expect(terms.map((t) => t.id)).toEqual([1, 2, 3]);
    expect(
      termEdges(terms)
        .map((e) => e.id)
        .sort(),
    ).toEqual([6, 7, 8, 9]);
  });
});
