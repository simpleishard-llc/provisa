// Copyright (c) 2026 Kenneth Stott
// Canary: 3e7c1b52-9d04-4f8a-b6a1-70c2de95f318
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.

// REQ-1586: dropping a table pill onto a graph frame expands it into its instances. One junction
// table backs several relationship types between the very same two tables, so an expansion that
// stopped at the first type found would draw one kind of edge and silently hide the others.

// REQ-2135: what a relationship pill dropped on a Cypher frame does to its query.

import { describe, expect, it } from "vitest";
import { buildRelationshipDrop } from "../pages/graph-drop";
import type { PathScope } from "../components/graph/dropPath";
import type { SchemaRel } from "../components/graph/graph-schema-types";

const GOLDEN = "PetStore:GoldenPet";
const PETS = "PetStore:Pets";
const INQUIRIES = "PetStore:Inquiries";
const NOTES = "Shelter:Notes";
const REPORT = "Shelter:Report";

const rel = (type: string, source: string, target: string): SchemaRel => ({
  type,
  source,
  target,
  properties: [],
  join: `${type} ${source} ${target}`,
  constantSource: false,
});
const RELS = [
  rel("HAS_PET", GOLDEN, PETS),
  rel("LITTERMATE", PETS, PETS),
  rel("MENTIONS", INQUIRIES, GOLDEN),
  rel("MENTIONS", NOTES, GOLDEN),
  rel("REPORTED", PETS, REPORT),
];
const scope = (...checked: string[]): PathScope => ({
  nodeLabels: [GOLDEN, PETS, INQUIRIES, NOTES, REPORT].map((l) => {
    const [domainLabel, tableLabel] = l.split(":");
    return { domainLabel, domainId: domainLabel, tableLabel, systemDomain: false };
  }),
  checkedDomains: new Set(checked),
});
const drop = (query: string, type: string, within = scope("PetStore")) =>
  buildRelationshipDrop(query, type, RELS, new Set([REPORT]), within);
const queryOf = (...args: Parameters<typeof drop>): string => {
  const done = drop(...args);
  if ("refused" in done) throw new Error(done.refused.key);
  return done.query;
};
const refusal = (...args: Parameters<typeof drop>) => {
  const done = drop(...args);
  return "refused" in done ? done.refused : done.query;
};
/** The MATCH each part added to the query starts its relationship with. */
const added = (query: string) => query.match(/^MATCH \(\w+\)-\[r[A-Z].*$/gm);

const PATTERN = `MATCH (a:${GOLDEN})-[r:HAS_PET]->(b:${PETS})`;
const QUERY = `${PATTERN} RETURN a, r, b LIMIT 25`;

describe("REQ-2135 a relationship dropped on a Cypher frame", () => {
  it("is a part of its own after the query, from the rows the query returns", () => {
    expect(queryOf(QUERY, "MENTIONS")).toBe(
      [
        PATTERN,
        "RETURN a, r, b, null AS rMENTIONS, null AS mMENTIONS",
        "LIMIT 25",
        "UNION ALL",
        PATTERN,
        "WITH *",
        "LIMIT 25",
        `MATCH (a)-[rMENTIONS:MENTIONS]-(mMENTIONS:${INQUIRIES})`,
        "RETURN a, r, b, rMENTIONS, mMENTIONS",
        "LIMIT 25",
      ].join("\n"),
    );
  });

  it("orders and skips the query's rows, not the relationships", () => {
    const query = queryOf(
      `${PATTERN} RETURN a, b.name ORDER BY b.name SKIP 5 LIMIT 10`,
      "MENTIONS",
    );
    expect(query.split("UNION ALL\n")[1]).toBe(
      [
        PATTERN,
        "WITH *",
        "ORDER BY b.name SKIP 5 LIMIT 10",
        `MATCH (a)-[rMENTIONS:MENTIONS]-(mMENTIONS:${INQUIRIES})`,
        "RETURN a, b.name, rMENTIONS, mMENTIONS",
        "LIMIT 10",
      ].join("\n"),
    );
  });

  it.each([
    ["DISTINCT", "DISTINCT a", "LIMIT 10"],
    ["an aggregate", "a, count(b) AS pets", "LIMIT 10"],
    ["an alias its ORDER BY names", "a, b.name AS pet", "ORDER BY pet LIMIT 10"],
  ])("pages after the RETURN where it has %s", (_what, own, paging) => {
    const query = queryOf(`${PATTERN} RETURN ${own} ${paging}`, "MENTIONS");
    expect(query.split("UNION ALL\n")[1]).toBe(
      [
        PATTERN,
        `MATCH (a)-[rMENTIONS:MENTIONS]-(mMENTIONS:${INQUIRIES})`,
        `RETURN ${own}, rMENTIONS, mMENTIONS`,
        paging,
      ].join("\n"),
    );
  });

  it("names its columns once where the query returns *", () => {
    expect(queryOf(`${PATTERN} RETURN *`, "MENTIONS")).toBe(
      [
        PATTERN,
        "WITH *, null AS rMENTIONS, null AS mMENTIONS",
        "RETURN *",
        "UNION ALL",
        PATTERN,
        `MATCH (a)-[rMENTIONS:MENTIONS]-(mMENTIONS:${INQUIRIES})`,
        "RETURN *",
      ].join("\n"),
    );
  });

  it("starts from the nodes an earlier drop added, and from no node twice", () => {
    const inquiries = `MATCH (i:${INQUIRIES}) RETURN i LIMIT 25`;
    const mentioned = queryOf(inquiries, "MENTIONS");
    expect(added(queryOf(mentioned, "HAS_PET"))).toEqual([
      `MATCH (i)-[rMENTIONS:MENTIONS]-(mMENTIONS:${GOLDEN})`,
      `MATCH (i)-[rMENTIONS:MENTIONS]-(mMENTIONS:${GOLDEN})`,
      `MATCH (mMENTIONS)-[rHASPET:HAS_PET]-(mHASPET:${PETS})`,
    ]);
    // i is read by the query and by the first drop's part: its mentions are read once.
    expect(
      added(queryOf(mentioned, "MENTIONS"))?.filter((m) => m.startsWith("MATCH (i)-[rMENTIONS2")),
    ).toHaveLength(1);
  });

  it("is a part of its own for each label at its other end, all with the same columns", () => {
    const query = queryOf(QUERY, "MENTIONS", scope());
    expect(added(query)).toEqual([
      `MATCH (a)-[rMENTIONS:MENTIONS]-(mMENTIONS:${INQUIRIES})`,
      `MATCH (a)-[rMENTIONS:MENTIONS]-(mMENTIONS:${NOTES})`,
    ]);
    expect(query.match(/^UNION ALL$/gm)).toHaveLength(2);
    expect(query.match(/^RETURN a, r, b, rMENTIONS, mMENTIONS$/gm)).toHaveLength(2);
    expect(query.match(/^LIMIT 25$/gm)).toHaveLength(5);
  });

  it("starts from every variable that has it, both ends of it among them", () => {
    const pets = `MATCH (x:${PETS}), (y:${PETS}) RETURN x, y`;
    expect(added(queryOf(pets, "HAS_PET"))).toEqual([
      `MATCH (x)-[rHASPET:HAS_PET]-(mHASPET:${GOLDEN})`,
      `MATCH (y)-[rHASPET:HAS_PET]-(mHASPET:${GOLDEN})`,
    ]);
    expect(added(queryOf(QUERY, "HAS_PET"))).toEqual([
      `MATCH (a)-[rHASPET:HAS_PET]-(mHASPET:${PETS})`,
      `MATCH (b)-[rHASPET:HAS_PET]-(mHASPET:${GOLDEN})`,
    ]);
  });

  it("reads one of a label to itself both ways", () => {
    expect(added(queryOf(QUERY, "LITTERMATE"))).toEqual([
      `MATCH (b)-[rLITTERMATE:LITTERMATE]-(mLITTERMATE:${PETS})`,
    ]);
  });

  it("names new columns when it is dropped again", () => {
    const twice = queryOf(queryOf(QUERY, "LITTERMATE"), "LITTERMATE");
    expect(twice).toContain("rLITTERMATE, mLITTERMATE, rLITTERMATE2, mLITTERMATE2");
  });

  it("adds nulls to a branch no node of which has it", () => {
    const query = queryOf(
      `MATCH (n:${GOLDEN}) RETURN n UNION ALL MATCH (n:${INQUIRIES}) RETURN n`,
      "HAS_PET",
    );
    expect(added(query)).toHaveLength(1);
    expect(query).toContain("RETURN n, null AS rHASPET, null AS mHASPET");
  });

  it("never repeats a query that writes", () => {
    const query = queryOf(`${PATTERN} SET b.seen = true RETURN a, b`, "HAS_PET");
    expect(query.match(/SET b\.seen/g)).toHaveLength(1);
    expect(query).toContain(`OPTIONAL MATCH (a)-[rHASPET:HAS_PET]-(mHASPET:${PETS})`);
  });

  it("writes the query tests/unit/test_cypher_drop_shapes.py runs", () => {
    const hr = [rel("WORKS_AT", "Person", "Company")];
    const labels = ["Person", "Company"].map((tableLabel) => ({
      domainLabel: null,
      domainId: "hr",
      tableLabel,
      systemDomain: false,
    }));
    const done = buildRelationshipDrop(
      "MATCH (p:Person)-[r:WORKS_AT]->(c:Company) RETURN p, r, c LIMIT 25",
      "WORKS_AT",
      hr,
      new Set(),
      { nodeLabels: labels, checkedDomains: new Set() },
    );
    expect("query" in done && done.query).toBe(
      [
        "MATCH (p:Person)-[r:WORKS_AT]->(c:Company)",
        "RETURN p, r, c, null AS rWORKSAT, null AS mWORKSAT",
        "LIMIT 25",
        "UNION ALL",
        "MATCH (p:Person)-[r:WORKS_AT]->(c:Company)",
        "WITH *",
        "LIMIT 25",
        "MATCH (p)-[rWORKSAT:WORKS_AT]-(mWORKSAT:Company)",
        "RETURN p, r, c, rWORKSAT, mWORKSAT",
        "LIMIT 25",
        "UNION ALL",
        "MATCH (p:Person)-[r:WORKS_AT]->(c:Company)",
        "WITH *",
        "LIMIT 25",
        "MATCH (c)-[rWORKSAT:WORKS_AT]-(mWORKSAT:Person)",
        "RETURN p, r, c, rWORKSAT, mWORKSAT",
        "LIMIT 25",
      ].join("\n"),
    );
  });

  it("says by name why it adds nothing", () => {
    const pets = `MATCH (b:${PETS}) RETURN b`;
    expect(refusal(pets, "MENTIONS")).toEqual({
      key: "graphFrame.sparqlDropNoEnd",
      values: { name: "MENTIONS" },
    });
    expect(refusal(pets, "REPORTED", scope())).toEqual({
      key: "graphFrame.sparqlDropEdgeParameterized",
      values: { name: "REPORTED" },
    });
    expect(refusal(QUERY, "MENTIONS", scope("Finance"))).toEqual({
      key: "graphFrame.sparqlDropNoPath",
      values: { name: "MENTIONS", classes: `${GOLDEN}, ${PETS}` },
    });
    expect(refusal("RETURN 1", "MENTIONS")).toEqual({ key: "graphFrame.cypherDropNoLabel" });
  });
});
