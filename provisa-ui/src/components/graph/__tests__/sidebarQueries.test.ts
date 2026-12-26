// Copyright (c) 2026 Kenneth Stott
// Canary: 309b48b5-9551-469b-b38f-01c7be0c2c85
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2376 (amended 2026-12-03, GENERATED QUERIES HAVE NO WILDCARDS): the Graph sidebar's chips
// name every label and relationship type their query reaches, from what the view draws. The
// Person/Company queries are the ones tests/unit/test_cypher_sidebar_shapes.py runs.

import { describe, expect, it } from "vitest";
import {
  allNodesQuery,
  allRelsQuery,
  propertyKeyQuery,
  relTypeQuery,
  sessionRelTypeQuery,
} from "../sidebarQueries";
import type { SchemaNodeLabel, SchemaRel } from "../graph-schema-types";

const label = (
  tableLabel: string,
  properties: string[],
  domainLabel: string | null = null,
  parameterized = false,
): SchemaNodeLabel => ({
  domainLabel,
  domainId: domainLabel?.toLowerCase() ?? null,
  systemDomain: false,
  tableLabel,
  tableId: 1,
  properties,
  pkColumns: ["id"],
  idColumn: "id",
  nativeFilterColumns: parameterized ? [{ name: "q", type: "varchar" }] : [],
  propertyTypes: {},
  scl1: null,
  scl2: null,
  scl3: null,
});

const rel = (
  type: string,
  source: string,
  target: string,
  properties: string[] = [],
): SchemaRel => ({
  type,
  source,
  target,
  properties,
  join: `${type} ${source} ${target}`,
  constantSource: false,
});

const PERSON = label("Person", ["id", "name"]);
const COMPANY = label("Company", ["id", "name", "founded"]);
const LABELS = [PERSON, COMPANY];
const RELS = [
  rel("KNOWS", "Person", "Person", ["since"]),
  rel("WORKS_AT", "Person", "Company"),
  rel("PARENT", "Company", "Company"),
];

/** A wildcard the requirement names: a node of no label, a hop of no type, a variable length. */
const WILDCARD = /\(\s*\w*\s*\)|-\[\s*\w*\s*\]-|-->|<--|\[[^\]]*\*/;

describe("the sidebar's chips name every label and type (REQ-2376)", () => {
  it("the * label chip matches each label the view draws, by name", () => {
    const q = allNodesQuery(LABELS);
    expect(q).toBe(
      "MATCH (n:Company) RETURN n LIMIT 25\nUNION ALL\nMATCH (n:Person) RETURN n LIMIT 25",
    );
    expect(q).not.toMatch(WILDCARD);
  });

  it("the * relationship chip matches each relationship by its type and its ends' labels", () => {
    const q = allRelsQuery(LABELS, RELS);
    expect(q).toBe(
      [
        "MATCH p=(:Company)-[:PARENT]->(:Company) RETURN p LIMIT 25",
        "MATCH p=(:Person)-[:KNOWS]->(:Person) RETURN p LIMIT 25",
        "MATCH p=(:Person)-[:WORKS_AT]->(:Company) RETURN p LIMIT 25",
      ].join("\nUNION ALL\n"),
    );
    expect(q).not.toMatch(WILDCARD);
  });

  it("a type's chip names both ends of each relationship of the type and returns them (REQ-2376)", () => {
    expect(relTypeQuery("KNOWS", LABELS, RELS)).toBe(
      "MATCH (a:Person)-[r:KNOWS]->(b:Person) RETURN a, r, b LIMIT 25",
    );
  });

  it("a type served between several label pairs is one MATCH per pair", () => {
    const rels = [...RELS, rel("PARENT", "Person", "Person")];
    expect(relTypeQuery("PARENT", LABELS, rels)).toBe(
      "MATCH (a:Company)-[r:PARENT]->(b:Company) RETURN a, r, b LIMIT 25\nUNION ALL\n" +
        "MATCH (a:Person)-[r:PARENT]->(b:Person) RETURN a, r, b LIMIT 25",
    );
  });

  it("a property key's chip reads it on each label and relationship holding it, and no other", () => {
    expect(propertyKeyQuery("name", LABELS, RELS)).toBe(
      [
        'MATCH (n:Company)\nWHERE n.name IS NOT NULL\nRETURN DISTINCT "node" AS entity, n.name AS name\nLIMIT 25',
        'MATCH (n:Person)\nWHERE n.name IS NOT NULL\nRETURN DISTINCT "node" AS entity, n.name AS name\nLIMIT 25',
      ].join("\nUNION ALL\n"),
    );
    expect(propertyKeyQuery("since", LABELS, RELS)).toBe(
      'MATCH (:Person)-[r:KNOWS]->(:Person)\nWHERE r.since IS NOT NULL\nRETURN DISTINCT "relationship" AS entity, r.since AS since\nLIMIT 25',
    );
  });

  it("writes domain labels whole", () => {
    const pets = label("Pets", ["id"], "PetStore");
    expect(allNodesQuery([pets])).toBe("MATCH (n:PetStore:Pets) RETURN n LIMIT 25");
  });

  it("names no parameterized label: its table reads nothing without its arguments", () => {
    const search = label("Search", ["id", "name"], null, true);
    const rels = [...RELS, rel("FOUND", "Search", "Person")];
    expect(allNodesQuery([...LABELS, search])).not.toContain("Search");
    expect(allRelsQuery([...LABELS, search], rels)).not.toContain("FOUND");
    expect(relTypeQuery("FOUND", [...LABELS, search], rels)).toBeNull();
    expect(propertyKeyQuery("name", [...LABELS, search], rels)).not.toContain("Search");
  });

  it("has no query when the view draws nothing to name", () => {
    expect(allNodesQuery([])).toBeNull();
    expect(allRelsQuery(LABELS, [])).toBeNull();
    expect(propertyKeyQuery("missing", LABELS, RELS)).toBeNull();
  });
});

// The queries tests/unit/test_session_type_pill.py runs.
describe("a session relationship type's pill (REQ-2176)", () => {
  it("returns the relationships with both ends, whatever they are", () => {
    expect(sessionRelTypeQuery("KNOWS", [rel("LIVES", "City", "Person")])).toBe(
      "MATCH (a)-[r:KNOWS]->(b) RETURN a, r, b LIMIT 25",
    );
  });

  it("reads a type the model holds too as the model's relationships and the session's", () => {
    const ofModel = "(a:Sales:City AND b:Sales:Person) OR (a:Sales:Pet AND b:Sales:Person)";
    expect(
      sessionRelTypeQuery("LIVES", [
        rel("LIVES", "Sales:Pet", "Sales:Person"),
        rel("LIVES", "Sales:City", "Sales:Person"),
        rel("KNOWS", "Sales:Person", "Sales:Person"),
      ]),
    ).toBe(
      `MATCH (a)-[r:LIVES]->(b) WHERE (${ofModel}) RETURN a, r, b LIMIT 25\nUNION ALL\n` +
        `MATCH (a)-[r:LIVES]->(b) WHERE NOT (${ofModel}) RETURN a, r, b LIMIT 25`,
    );
  });

  it("writes a type that is no plain name in backticks", () => {
    expect(sessionRelTypeQuery("likes `a` lot", [])).toBe(
      "MATCH (a)-[r:`likes ``a`` lot`]->(b) RETURN a, r, b LIMIT 25",
    );
  });
});
