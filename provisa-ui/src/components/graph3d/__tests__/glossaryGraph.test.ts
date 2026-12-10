// Copyright (c) 2026 Kenneth Stott
// Canary: 5d2b8e47-9a16-4c03-b7f5-3e1c6a9d8f20
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2130: the glossary's Ontology View, as REQ-2130's scenario sets it: a concrete term bound to
// a column, a concept linked to it by KIND_OF, an undefined term bound to a column, a concept with
// no edges, a deprecated term and a retired term.

import { describe, expect, it } from "vitest";
import {
  ONTOLOGY_SCOPE,
  layoutGraph,
  visibleGraph,
  type GraphData,
  type GraphFilters,
  type LayerId,
} from "../graphModel";
import { glossaryGraph, type TermEdgeRow, type TermRow } from "../ontologyData";
import { NO_FILTERS } from "../graphModel";

const NO_FILTERS_ONTOLOGY: GraphFilters = { ...NO_FILTERS };

const ref = (table: number, column: string, product?: string) => ({
  columnKey: `${table}:${column}`,
  columnName: column,
  tableId: table,
  tableName: `t${table}`,
  domainId: "sales",
  registeredTable: {
    id: table,
    dataProductTables: product
      ? [{ dataProduct: { id: product, name: product, domainId: "sales" } }]
      : [],
  },
});

const term = (id: number, name: string, over: Partial<TermRow>): TermRow => ({
  id,
  name,
  definition: `${name}, as the business uses it.`,
  refCount: 0,
  deprecated: false,
  retired: false,
  status: "approved",
  grounding: "grounded",
  domains: [{ domainId: "sales" }],
  refs: [],
  ...over,
});

const TERMS: TermRow[] = [
  term(1, "Customer", { refCount: 1, refs: [ref(10, "email", "c360")] }),
  term(2, "Party", { refCount: 0, domains: [{ domainId: "*" }] }),
  term(3, "Loyalty tier", {
    definition: null,
    status: "draft",
    refCount: 1,
    refs: [ref(10, "tier")],
  }),
  term(4, "Concept", { refCount: 0, status: "draft", grounding: "not_grounded" }),
  term(5, "Old customer", {
    deprecated: true,
    status: "deprecated",
    grounding: "not_grounded",
    domains: [{ domainId: "finance" }],
  }),
  term(6, "Ancient", { retired: true, status: "retired", grounding: "not_grounded" }),
];
const EDGES: TermEdgeRow[] = [
  { id: 1, fromTermId: 1, toTermId: 2, relType: "KIND_OF" },
  { id: 2, fromTermId: 5, toTermId: 1, relType: "REPLACES" },
  { id: 3, fromTermId: 3, toTermId: 1, relType: "PART_OF" },
];

const G: GraphData = glossaryGraph(TERMS, EDGES);
const node = (g: GraphData, id: string) => g.nodes.find((n) => n.id === id);
const ids = (g: GraphData) => g.nodes.map((n) => n.id).sort();
const defaults: GraphFilters = {
  domains: [],
  tags: [],
  sensitivities: [],
  focus: [],
  edgeTypes: [],
  hiddenStatuses: ONTOLOGY_SCOPE.hiddenStatuses,
};
const preset = (p: "ontology" | "taxonomy") => {
  const found = ONTOLOGY_SCOPE.presets[p];
  if (!found) throw new Error(p);
  return found;
};
const view = (layers: LayerId[], filters: GraphFilters = defaults) =>
  visibleGraph(G, new Set(layers), filters, new Set(), ONTOLOGY_SCOPE);

describe("the Ontology View's terms", () => {
  it("marks a class whose tables are not all declared one entity, naming its tables", () => {
    const tables = [
      { id: 10, tableName: "customers", domainId: "sales" },
      { id: 11, tableName: "contacts", domainId: "crm" },
    ];
    const g = glossaryGraph(
      [
        term(1, "Customer", { tables, identityGap: true }),
        term(2, "Order", { tables: tables.slice(0, 1), identityGap: false }),
      ],
      [],
    );
    const node = (id: string) => g.nodes.find((n) => n.id === id);
    expect(node("term:1")?.unlinkedTables).toEqual(["sales.customers", "crm.contacts"]);
    expect(node("term:2")?.unlinkedTables).toBeUndefined();
  });

  it("leaves a parameterized table out of a class's unlinked tables, as the finding does", () => {
    // REQ-2130/2141: a parameterized table (REQ-1986) is never joined as the same entity, so the
    // unlinked_tables finding does not list it; the graph badge names what the finding names.
    const tables = [
      { id: 10, tableName: "customers", domainId: "sales" },
      { id: 11, tableName: "contacts", domainId: "crm" },
      {
        id: 12,
        tableName: "customers_on",
        domainId: "sales",
        tableColumns: [{ columnKey: "12:as_of", parameterOpaque: true }],
      },
    ];
    const g = glossaryGraph([term(1, "Customer", { tables, identityGap: true })], []);
    const node = g.nodes.find((n) => n.id === "term:1");
    expect(node?.unlinkedTables).toEqual(["sales.customers", "crm.contacts"]);
  });

  it("carries a term's grounding on its node, and none for a term that reaches no data", () => {
    expect(node(G, "term:1")?.grounding).toBe("grounded");
    expect(node(G, "term:4")?.grounding).toBeUndefined();
  });

  it("names a draft term by its title, its standing marked by style alone", () => {
    expect(node(G, "term:3")).toMatchObject({ status: "draft", label: "Loyalty tier" });
    expect(node(G, "term:4")).toMatchObject({ status: "draft", label: "Concept" });
    expect(node(G, "term:1")).toMatchObject({ status: "approved", label: "Customer" });
    expect(G.nodes.some((n) => /undefined|·/.test(n.label))).toBe(false);
    // The definition rides along for the side panel, never in the label; none, nothing.
    expect(node(G, "term:1")?.definition).toBe("Customer, as the business uses it.");
    expect(node(G, "term:3")?.definition).toBeUndefined();
  });

  it("draws a term the server answered no domains and no references for (null lists)", () => {
    const g = glossaryGraph([term(7, "Lone", { domains: null, refs: null })], []);
    expect(node(g, "term:7")?.label).toBe("Lone");
  });

  it("gives each term its role -- class, property or concept -- and marks columns a product holds", () => {
    expect(node(G, "term:2")?.role).toBe("concept");
    expect(node(G, "term:1")?.role).toBe("property");
    const grounded = glossaryGraph(
      [term(9, "Order", { tables: [{ id: 20, tableName: "orders", domainId: "sales" }] })],
      [],
    );
    expect(node(grounded, "term:9")?.role).toBe("class");
    // customers.email's table is c360's; customers.tier's too, so both are in a product.
    expect(node(G, "c:10:email")?.inProduct).toBe(true);
  });

  it("shows draft and deprecated terms by default and hides retired ones", () => {
    const g = view(preset("ontology").layers);
    expect(ids(g)).toEqual(expect.arrayContaining(["term:3", "term:4", "term:5"]));
    expect(ids(g)).not.toContain("term:6");
    expect(node(g, "term:5")?.status).toBe("deprecated");
    const all = view(preset("ontology").layers, { ...defaults, hiddenStatuses: [] });
    expect(ids(all)).toContain("term:6");
    const noProposals = view(preset("ontology").layers, {
      ...defaults,
      hiddenStatuses: ["draft", "retired"],
    });
    expect(ids(noProposals)).not.toContain("term:3");
  });
});

describe("the Ontology View's domains", () => {
  it("links a term to each domain it is in, an enterprise-wide one to every domain", () => {
    const into = (id: string) =>
      G.edges
        .filter((e) => e.kind === "in_domain" && e.a === id)
        .map((e) => e.b)
        .sort();
    expect(into("term:1")).toEqual(["d:sales"]);
    expect(into("term:2")).toEqual(["d:finance", "d:sales"]);
    // Not coloured by domain: a term carries no colour of its own, only links.
    expect(node(G, "term:2")?.domains).toBeUndefined();
  });

  it("a domain filter keeps an enterprise-wide term", () => {
    const g = view(preset("ontology").layers, { ...defaults, domains: ["finance"] });
    expect(ids(g)).toContain("term:2");
    expect(ids(g)).not.toContain("term:1");
  });
});

describe("the Ontology View's presets", () => {
  it("Ontology draws every edge type", () => {
    const g = view(preset("ontology").layers);
    expect(
      g.edges
        .filter((e) => e.kind === "term_edge")
        .map((e) => e.label)
        .sort(),
    ).toEqual(["KIND_OF", "PART_OF", "REPLACES"]);
  });

  it("Taxonomy draws only KIND_OF and PART_OF, as a tree from the top down", () => {
    const tax = preset("taxonomy");
    const g = view(tax.layers, { ...defaults, edgeTypes: tax.edgeTypes ?? [] });
    expect(g.edges.map((e) => e.label).sort()).toEqual(["KIND_OF", "PART_OF"]);
    const at = layoutGraph(g, "layered");
    const y = (id: string) => (at.get(id) as number[])[1];
    // Party above Customer, Customer above its part.
    expect(y("term:2")).toBeGreaterThan(y("term:1"));
    expect(y("term:1")).toBeGreaterThan(y("term:3"));
  });

  it("the data layer, off by default, adds the products of the columns' tables", () => {
    expect(preset("ontology").layers).not.toContain("data");
    const g = view([...preset("ontology").layers, "data"]);
    expect(ids(g)).toEqual(expect.arrayContaining(["t:10", "p:c360", "c:10:email"]));
    // A column is drawn as itself, joined to its table, and the term IS it.
    expect(g.edges.find((e) => e.kind === "term_binding" && e.a === "term:1")?.b).toBe(
      "c:10:email",
    );
    expect(g.edges).toEqual(
      expect.arrayContaining([
        expect.objectContaining({ kind: "has_column", a: "c:10:email", b: "t:10" }),
      ]),
    );
  });

  it("draws a class term's tables with the ontology: the term IS the table, a cylinder", () => {
    const grounded = glossaryGraph(
      [term(7, "Order", { tables: [{ id: 20, tableName: "orders", domainId: "sales" }] })],
      [],
    );
    const on = (layers: LayerId[]) =>
      visibleGraph(grounded, new Set(layers), NO_FILTERS_ONTOLOGY, new Set(), ONTOLOGY_SCOPE);
    const g = on(["ontology"]);
    expect(g.nodes.find((n) => n.id === "t:20")).toMatchObject({
      type: "table",
      label: "sales.orders",
      stored: true,
    });
    expect(g.edges).toEqual([
      expect.objectContaining({ kind: "term_binding", a: "term:7", b: "t:20", label: "IS" }),
    ]);
    // Not drawn without the ontology.
    expect(on(["domains"]).nodes.map((n) => n.id)).not.toContain("t:20");
  });
});

describe("a draft named for a column, with Domains alone drawn", () => {
  it("is drawn linked to its table's domain, its refs not read", () => {
    // Read as the query reads it under Layers: Domains -- no refs, no tables, no term edges; its
    // domain the server's (term_domains: its refs' tables' domain).
    const draft = term(7, "shift end", {
      definition: null,
      status: "draft",
      refCount: 1,
      refs: undefined,
      domains: [{ domainId: "shelter" }],
    });
    const g = visibleGraph(
      glossaryGraph([draft], []),
      new Set(["ontology", "domains"]),
      NO_FILTERS_ONTOLOGY,
      new Set(),
      ONTOLOGY_SCOPE,
    );
    expect(g.nodes.map((n) => n.id).sort()).toEqual(["d:shelter", "term:7"]);
    expect(g.edges.map((e) => [e.kind, e.a, e.b])).toEqual([["in_domain", "term:7", "d:shelter"]]);
  });
});
