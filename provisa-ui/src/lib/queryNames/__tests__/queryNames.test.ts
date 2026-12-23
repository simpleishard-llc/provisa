// Copyright (c) 2026 Kenneth Stott
// Canary: 43d19949-8e3f-4c75-9926-49d1a12d0388
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2376 (amended 2026-12-23): the objects a query names, in each language, with their domains.

import { describe, expect, it } from "vitest";
import { buildSchema } from "graphql";
import { cypherNames, type CypherLabel, type CypherRel } from "../cypher";
import { graphqlNames } from "../graphql";
import { domainInPath, outsideSelection, type NamedObject } from "../names";
import { sparqlNames } from "../sparql";
import { sqlNames } from "../sql";

const said = (names: readonly NamedObject[]) => names.map((n) => [n.text, ...n.domains]);

describe("outsideSelection", () => {
  const name = (...domains: string[]): NamedObject => ({ text: "x", from: 0, to: 1, domains });
  const sel = (checked: string[], domainsEnabled = true) => ({
    domains: ["sales", "ops", "hr"],
    checkedDomains: new Set(checked),
    domainsEnabled,
  });

  it("gives the names no selected domain has, with the domains the role reads", () => {
    const names = [name("sales"), name("ops"), name("secret"), name("ops", "secret"), name()];
    expect(outsideSelection(names, sel(["sales"])).map((n) => n.domains)).toEqual([
      ["ops"],
      ["ops"],
    ]);
  });
  it("counts a name of several domains inside when one of them is selected", () => {
    expect(outsideSelection([name("sales", "ops")], sel(["sales"]))).toEqual([]);
  });
  it("gives none where nothing is selected, or domains are off: nothing is narrowed", () => {
    expect(outsideSelection([name("ops")], sel([]))).toEqual([]);
    expect(outsideSelection([name("ops")], sel(["sales"], false))).toEqual([]);
  });
});

describe("domainInPath", () => {
  it("finds a domain by its id or its SQL name", () => {
    expect(said(domainInPath("pet-store", ["pet-store"]))).toEqual([["pet-store", "pet-store"]]);
    expect(said(domainInPath("pet_store", ["pet-store"]))).toEqual([["pet_store", "pet-store"]]);
    expect(domainInPath("other", ["pet-store"])).toEqual([]);
  });
});

describe("sqlNames", () => {
  const RELATIONS = [
    { schema: "pet_store", names: ["pets", "Order Lines"], domains: ["pet-store"] },
    { schema: "ops", names: ["queries"], domains: ["ops"] },
    { schema: "metrics", names: ["revenue"], domains: ["sales", "finance"] },
  ];
  const names = (sql: string) => said(sqlNames(sql, RELATIONS));

  it("reads qualified names, quoted or not, whatever their case", () => {
    expect(names('SELECT * FROM "pet_store"."pets" p JOIN OPS.queries q ON p.id = q.id')).toEqual([
      ['"pet_store"."pets"', "pet-store"],
      ["OPS.queries", "ops"],
    ]);
    expect(names('SELECT 1 FROM pet_store."Order Lines"')).toEqual([
      ['pet_store."Order Lines"', "pet-store"],
    ]);
  });
  it("reads a bare name that is read from, and not one a WITH defines or a column has", () => {
    expect(names("SELECT queries FROM pets")).toEqual([["pets", "pet-store"]]);
    expect(names("WITH pets AS (SELECT 1) SELECT * FROM pets")).toEqual([]);
  });
  it("reads nothing in a string or a comment", () => {
    expect(names("SELECT 'from ops.queries' -- ops.queries\n/* ops.queries */")).toEqual([]);
  });
  it("gives a metric every domain it is of", () => {
    expect(names("SELECT metrics.revenue")).toEqual([["metrics.revenue", "sales", "finance"]]);
  });
  it("says where each name stands", () => {
    const sql = "-- ops.queries\nSELECT * FROM ops.queries";
    const [n] = sqlNames(sql, RELATIONS);
    expect(sql.slice(n.from, n.to)).toBe("ops.queries");
    expect(n.from).toBeGreaterThan(15);
  });
});

const LABELS: CypherLabel[] = [
  { domainLabel: "PetStore", domainId: "pet-store", tableLabel: "Pets" },
  { domainLabel: "Ontology", domainId: "ontology", tableLabel: "Terms" },
  { domainLabel: "Shelter", domainId: "shelter", tableLabel: "Breeds" },
  { domainLabel: "Vet", domainId: "vet", tableLabel: "Breeds" },
];
const RELS: CypherRel[] = [
  { type: "HAS_TERM", source: "PetStore:Pets", target: "Ontology:Terms" },
  { type: "HAS_BREED", source: "PetStore:Pets", target: "Shelter:Breeds" },
  { type: "HAS_BREED", source: "PetStore:Pets", target: "Vet:Breeds" },
];

describe("cypherNames", () => {
  const names = (q: string) => said(cypherNames(q, LABELS, RELS));

  it("reads a node's labels, and no key of its map", () => {
    expect(names("MATCH (t:Ontology:Terms {id: 29, x: Pets}) RETURN t")).toEqual([
      ["Ontology", "ontology"],
      ["Terms", "ontology"],
    ]);
  });
  it("reads a bare label as every domain's that has it, and a qualified one as its own", () => {
    expect(names("MATCH (b:Breeds) RETURN b")).toEqual([["Breeds", "shelter", "vet"]]);
    expect(names("MATCH (b:Vet:Breeds) RETURN b")).toEqual([
      ["Vet", "vet"],
      ["Breeds", "vet"],
    ]);
  });
  it("reads a relationship type as both its ends', where only one pair has it", () => {
    expect(names("MATCH ()-[r:HAS_TERM*1..3]->() RETURN r")).toEqual([
      ["HAS_TERM", "pet-store"],
      ["HAS_TERM", "ontology"],
    ]);
    expect(names("MATCH ()-[:HAS_BREED]->() RETURN 1")).toEqual([]);
  });
  it("reads a subquery's labels, a WHERE's, and a quoted one's", () => {
    expect(names("MATCH (n) WHERE EXISTS { MATCH (n)--(:Terms) } RETURN n")).toEqual([
      ["Terms", "ontology"],
    ]);
    expect(names("MATCH (n) WHERE n:`Terms` RETURN n")).toEqual([["Terms", "ontology"]]);
  });
  it("reads nothing in a string or a comment", () => {
    expect(names("MATCH (n) WHERE n.x = '(:Terms)' // (:Terms)\nRETURN n")).toEqual([]);
  });
});

describe("sparqlNames", () => {
  const TERMS = "https://p/vocab/ontology/Terms";
  const VOCABULARY = {
    classes: [
      {
        iri: TERMS,
        kind: "table" as const,
        labels: ["Ontology:Terms"],
        parameterized: false,
        parameterized_labels: [],
        superclasses: [],
      },
    ],
    predicates: [{ iri: `${TERMS}#name`, kind: "column" as const, label: "Ontology:Terms" }],
    edges: [
      {
        iri: "https://p/vocab/rel/HAS_TERM",
        type: "HAS_TERM",
        source: "PetStore:Pets",
        target: "Ontology:Terms",
        join: "j",
      },
    ],
    concepts: [
      { iri: "https://p/vocab/term/pet", name: "pet", definition: null, domains: ["pet-store"] },
    ],
  };
  const PREFIXES = {
    ontology: "https://p/vocab/ontology/",
    rel: "https://p/vocab/rel/",
    term: "https://p/vocab/term/",
  };
  const names = (q: string) => said(sparqlNames(q, VOCABULARY, PREFIXES, LABELS));

  it("reads classes, predicates, relationships and terms, by prefix or IRI", () => {
    expect(
      names(`SELECT * { ?t a ontology:Terms . ?t <${TERMS}#name> ?n . ?p rel:HAS_TERM ?t }`),
    ).toEqual([
      ["ontology:Terms", "ontology"],
      [`<${TERMS}#name>`, "ontology"],
      ["rel:HAS_TERM", "pet-store"],
      ["rel:HAS_TERM", "ontology"],
    ]);
    expect(names("SELECT * { term:pet ?p ?o }")).toEqual([["term:pet", "pet-store"]]);
  });
  it("reads by the query's own prefixes, and nothing in their declaration, a string or a comment", () => {
    expect(
      names(
        'PREFIX o: <https://p/vocab/ontology/>\n# ontology:Terms\nSELECT * { ?t a o:Terms ; ?p "ontology:Terms" }',
      ),
    ).toEqual([["o:Terms", "ontology"]]);
  });
});

describe("graphqlNames", () => {
  // No domain prefixes the model's names (naming.domain_prefix off): only what the server says of
  // each root field tells its domain.
  const SCHEMA = buildSchema(`
    type Query {
      pets(where: PetsBool): [Pets]
      petsAggregate: PetsAggregate
      on_terms(where: TermsBool): [ON_Terms]
      reindex: Int
    }
    type Mutation { insertPets: PetsResponse }
    input PetsBool { id: Int }
    input TermsBool { id: Int }
    type Pets { id: Int vet: Vets }
    type Vets { id: Int }
    type PetsAggregate { count: Int nodes: [Pets] }
    type PetsResponse { affected_rows: Int returning: [Pets] }
    type ON_Terms { id: Int name: String }
  `);
  const MODEL = {
    rootFields: [
      { domainId: "pet-store", tableName: "pets", field: "pets" },
      { domainId: "ontology", tableName: "_terms", field: "on_terms" },
    ],
    commands: [
      {
        domainId: "ops",
        name: "reindex",
        graphqlRoot: "Query",
        graphqlField: "reindex",
        grpc: null,
      },
    ],
  };
  const names = (q: string) => said(graphqlNames(q, SCHEMA, MODEL));

  it("reads a root field by its own name, not its alias, and a command", () => {
    expect(names("{ _terms: on_terms { id } reindex }")).toEqual([
      ["on_terms", "ontology"],
      ["reindex", "ops"],
    ]);
  });
  it("reads what wraps a table as the table's", () => {
    expect(names("{ petsAggregate { count } }")).toEqual([["petsAggregate", "pet-store"]]);
    expect(names("mutation { insertPets { affected_rows } }")).toEqual([
      ["insertPets", "pet-store"],
    ]);
  });
  it("reads a fragment's type and a variable's", () => {
    expect(
      names(
        "query Q($w: TermsBool) { on_terms(where: $w) { ...F } } fragment F on ON_Terms { id }",
      ),
    ).toEqual([
      ["TermsBool", "ontology"],
      ["on_terms", "ontology"],
      ["ON_Terms", "ontology"],
    ]);
  });
  it("reads none of a field the role does not have, nor of text that does not parse", () => {
    expect(names("{ secrets { id } }")).toEqual([]);
    expect(names("{ on_terms { ")).toEqual([]);
  });
});
