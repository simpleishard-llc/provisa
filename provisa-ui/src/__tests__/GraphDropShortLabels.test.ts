// Copyright (c) 2026 Kenneth Stott
// Canary: 8f27c1ab-4d90-4b3e-a6f8-52e1d7c03b96
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1586, REQ-2135, REQ-2168: a drop reads a label as the server does (translator.py's
// _resolve_node_type): one written without its domain is every domain's that has it. It judges a
// query by its clauses, never by a word in a procedure's name, a string or a property, so the
// virtual relationships a query makes stay in its answer. The maintainer's case (2026-12-25):
// AnimalBreeds dropped on CARED was refused, "no relationship to Pets, Employees".

import { describe, expect, it } from "vitest";
import {
  buildDropExpansion,
  nodePathQuery,
  virtualResult,
  type DropExpansion,
} from "../pages/graph-drop";
import { labelsRead, type PathScope } from "../components/graph/dropPath";
import type { SchemaRel } from "../components/graph/graph-schema-types";
import type { GNode } from "../components/graph/graph-model";
import en from "../i18n/locales/en/graphFrame.json";

const rel = (type: string, source: string, target: string): SchemaRel => ({
  type,
  source,
  target,
  properties: [],
  join: `${type} ${source} ${target}`,
  constantSource: false,
});

const PETS = "PetStore:Pets";
const USERS = "PetStore:Users";
const BREEDS = "Shelter:AnimalBreeds";
const ASSIGNMENTS = "Shelter:Assignments";
const EMPLOYEES = "Shelter:Employees";
const STAFF = "Shelter:Users";

const scopeOf = (...labels: (string | [string, number])[]): PathScope => ({
  nodeLabels: labels.map((l, i) => {
    const [label, tableId] = typeof l === "string" ? [l, i + 1] : l;
    const [domainLabel, tableLabel] = label.split(":");
    const domainId = domainLabel.toLowerCase();
    return {
      domainLabel,
      domainId,
      tableLabel,
      tableId,
      systemDomain: domainId === "ontology" || domainId === "meta",
    };
  }),
  checkedDomains: new Set(),
});
const DEMO = scopeOf(PETS, USERS, BREEDS, ASSIGNMENTS, EMPLOYEES);

const RELS = [
  rel("ASSIGNMENT_BREED", ASSIGNMENTS, BREEDS),
  rel("BREED_ASSIGNMENTS", BREEDS, ASSIGNMENTS),
  rel("ASSIGNMENT_EMPLOYEE", ASSIGNMENTS, EMPLOYEES),
  rel("BREED_INFO", PETS, BREEDS),
];
const CARED =
  "MATCH (p:Pets)-[:BREED_INFO]->()-[:BREED_ASSIGNMENTS]->()-[:ASSIGNMENT_EMPLOYEE]->(e:Employees)\n" +
  "RETURN p, e, apoc.create.vRelationship(p, 'CARED_FOR_BY', {}, e)";

const drop = (query: string, label: string, rels = RELS, scope = DEMO) =>
  buildDropExpansion(query, label, rels, new Set(), scope);
function expand(query: string, label: string, rels = RELS, scope = DEMO): DropExpansion {
  const done = drop(query, label, rels, scope);
  if ("refused" in done) throw new Error(JSON.stringify(done.refused));
  return done;
}

describe("a label written without its domain", () => {
  it("joins the maintainer's query and keeps its virtual relationships", () => {
    const out = expand(CARED, BREEDS);
    // tests/integration/test_demo_http_surfaces_e2e.py runs this statement.
    expect(out.query).toBe(
      [
        "MATCH (p:PetStore:Pets)-[:BREED_INFO]->(:Shelter:AnimalBreeds)" +
          "-[:BREED_ASSIGNMENTS]->(:Shelter:Assignments)" +
          "-[:ASSIGNMENT_EMPLOYEE]->(e:Shelter:Employees)",
        "OPTIONAL MATCH (p)-[rAnimalBreeds:BREED_INFO]-(mAnimalBreeds:Shelter:AnimalBreeds)",
        "RETURN p, e, apoc.create.vRelationship(p, 'CARED_FOR_BY', {}, e), " +
          "rAnimalBreeds, mAnimalBreeds",
      ].join("\n"),
    );
    expect(out.notices).toEqual([{ key: "graphFrame.cypherDropLabelled" }]);
  });

  it("joins a query with no virtual element, its text kept", () => {
    expect(expand("MATCH (p:Pets) RETURN p", BREEDS).query).toBe(
      [
        "MATCH (p:Pets)",
        "OPTIONAL MATCH (p)-[rAnimalBreeds:BREED_INFO]-(mAnimalBreeds:Shelter:AnimalBreeds)",
        "RETURN p, rAnimalBreeds, mAnimalBreeds",
      ].join("\n"),
    );
  });

  it("joins labels written in either order", () => {
    expect(expand("MATCH (p:Pets:PetStore) RETURN p", BREEDS).query).toContain("(p)-[");
  });

  it("names the label as written when nothing joins it", () => {
    expect(drop("MATCH (p:Pets) RETURN p", USERS)).toEqual({
      refused: {
        key: "graphFrame.sparqlDropNoPath",
        values: { name: USERS, classes: "Pets" },
      },
    });
  });
});

describe("a label several domains have", () => {
  const scope = scopeOf(PETS, USERS, STAFF, BREEDS);
  const rels = [rel("OWNS", USERS, PETS), rel("BREED_INFO", PETS, BREEDS)];

  it("is read from each, as the server reads it: one MATCH per domain, every row kept", () => {
    const out = expand("MATCH (u:Users) RETURN u LIMIT 5", PETS, rels, scope);
    expect(out.query).toBe(
      [
        "MATCH (u:PetStore:Users)",
        "OPTIONAL MATCH (u)-[rPets:OWNS]-(mPets:PetStore:Pets)",
        "RETURN u, rPets, mPets",
        "LIMIT 5",
        "UNION ALL",
        "MATCH (u:Shelter:Users)",
        "RETURN u, null AS rPets, null AS mPets",
        "LIMIT 5",
      ].join("\n"),
    );
    expect(out.notices).toEqual([]);
  });

  it("is the one its relationship joins", () => {
    const out = expand("MATCH (u:Users)-[:OWNS]->(p:Pets) RETURN u, p", BREEDS, rels, scope);
    expect(out.query).not.toContain("UNION");
    expect(out.query).toContain("MATCH (u:PetStore:Users)-[:OWNS]->(p:PetStore:Pets)");
  });

  it("is asked for its domain where the query is no single MATCH", () => {
    expect(drop("MATCH (u:Users) WITH u RETURN u", PETS, rels, scope)).toEqual({
      refused: { key: "graphFrame.cypherDropManyDomains", values: { name: "Users" } },
    });
  });
});

describe("labelsRead", () => {
  const nodes = scopeOf(
    PETS,
    USERS,
    STAFF,
    ["Ontology:Pets", -7],
    ["Ontology:Person", -8],
    ["Ontology:Terms", 90],
    ["PetStore:Terms", 91],
  ).nodeLabels;

  it("gives a bare label to a table before a Class, and to every table that has it", () => {
    expect(labelsRead("Pets", nodes)).toEqual([PETS]);
    expect(labelsRead("Ontology:Pets", nodes)).toEqual(["Ontology:Pets"]);
    expect(labelsRead("Person", nodes)).toEqual(["Ontology:Person"]);
    expect(labelsRead("Terms", nodes)).toEqual(["Ontology:Terms", "PetStore:Terms"]);
    expect(labelsRead("Users", nodes)).toEqual([USERS, STAFF]);
  });

  it("reads a domain's label as each of its tables, and leaves one no table has as written", () => {
    expect(labelsRead("Shelter", nodes)).toEqual([STAFF]);
    expect(labelsRead("Nowhere", nodes)).toEqual(["Nowhere"]);
    expect(labelsRead("pets", nodes)).toEqual(["pets"]);
  });
});

describe("a query judged by its clauses", () => {
  const AT = "MATCH (p:Pets)-[:BREED_INFO]->(b)";

  it.each([
    ["a string", "WHERE p.name = 'create or merge' RETURN p"],
    ["STARTS WITH", "WHERE p.name STARTS WITH 'R' RETURN p"],
    ["a property", "WHERE p.set = 1 RETURN p"],
    ["a UNION in a string", "WHERE p.owner = 'Credit Union' RETURN p"],
    ["a RETURN in a string", "WHERE p.x = 1 RETURN p, 'return to sender' AS s"],
  ])("labels it past %s", (_, rest) => {
    const { query } = expand(`${AT} ${rest}`, EMPLOYEES);
    expect(query).toContain("MATCH (p:PetStore:Pets)-[:BREED_INFO]->(b:Shelter:AnimalBreeds)");
    // The drop's hops stand between the query's own WHERE and its RETURN.
    for (const own of rest.split(/ (?=RETURN p)/)) expect(query).toContain(`\n${own}`);
    expect(query).toMatch(/, b, r\w+, m\w+, r\w+, m\w+$/);
  });

  it("finds the paging of the query, not one in an argument", () => {
    const { query } = expand("MATCH (p:Pets) RETURN f(p, 'a limit b') AS p LIMIT 3", BREEDS);
    expect(query).toContain("RETURN f(p, 'a limit b') AS p, rAnimalBreeds, mAnimalBreeds\nLIMIT 3");
  });

  it("does not take an argument for a returned variable, nor DISTINCT for part of one", () => {
    expect(expand(`${AT} RETURN DISTINCT b, f(p, b, 1) AS x`, EMPLOYEES).query).toContain(
      "RETURN DISTINCT b, f(p, b, 1) AS x, r",
    );
    expect(expand(`${AT} RETURN p, f(p, b, 1) AS x`, EMPLOYEES).query).toContain(
      "RETURN p, f(p, b, 1) AS x, b, r",
    );
  });

  it("still leaves a query that writes as it is", () => {
    expect(drop("MATCH (p) CREATE (q) RETURN p", BREEDS)).toEqual({
      refused: { key: "graphFrame.cypherDropNoLabel" },
    });
  });
});

describe("virtual nodes (REQ-2168)", () => {
  const node = (id: number, virtual?: boolean): GNode => ({
    id,
    label: PETS,
    tableLabel: "Pets",
    properties: { id },
    ...(virtual ? { virtual } : {}),
  });
  const refused = { refused: { key: "graphFrame.cypherVirtualNoRel" } };

  it("say they have no relationships in the model where a result has no other node", () => {
    expect(virtualResult([node(-9, true), node(-8, true)])).toEqual(refused);
    expect(virtualResult([node(-9, true), node(1)])).toBeNull();
    expect(virtualResult([])).toBeNull();
    expect(en.graphFrame.cypherVirtualNoRel).toMatch(/virtual/i);
    expect(en.graphFrame.cypherDropManyDomains).toContain("{{name}}");
  });

  it("say so when either end of a dragged pair is one, whatever its label", () => {
    const paths = (a: GNode, b: GNode) =>
      nodePathQuery(a, b, () => "id", [rel("KNOWS", PETS, PETS)], new Set(), DEMO);
    expect(paths(node(1), node(-9, true))).toEqual(refused);
    expect(paths(node(-9, true), node(1))).toEqual(refused);
    expect(paths(node(1), node(2))).toHaveProperty("query");
  });
});
