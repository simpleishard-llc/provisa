// Copyright (c) 2026 Kenneth Stott
// Canary: 9d4f2a61-7b3e-4c85-a0e9-5f1b8c2d6e74
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-410: hiding a node puts its exclusion on the MATCH clause that binds it, where it filters
// what that clause binds; a WHERE before RETURN belongs to the last OPTIONAL MATCH and filters
// nothing else. A node hidden twice is listed once. The fixture's `excluded` is the query the
// explorer writes for its `hide` list; tests/unit/test_cypher_graph_exclusion_placement.py runs
// that query through the Cypher translator and proves the hidden nodes are not returned.

import { describe, it, expect } from "vitest";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { injectExclusion } from "../graph-model";

interface Hide {
  tableLabel: string;
  pkCol: string;
  pkValue: string;
}
const fixture = JSON.parse(
  readFileSync(
    resolve(__dirname, "../../../../../tests/fixtures/graph_exclusion/hidden_nodes.json"),
    "utf8",
  ),
) as { query: string; hide: Hide[]; excluded: string };

function hideAll(query: string, hide: Hide[]): string {
  return hide.reduce((q, h) => {
    const next = injectExclusion(q, h.tableLabel, "0", h.pkCol, h.pkValue);
    expect(next).not.toBeNull();
    return next!;
  }, query);
}

describe("injectExclusion placement", () => {
  it("writes the fixture's query: each exclusion on the clause binding its variable", () => {
    expect(hideAll(fixture.query, fixture.hide)).toBe(fixture.excluded);
  });

  it("puts a MATCH-bound node's exclusion on that MATCH, before every OPTIONAL MATCH", () => {
    const out = injectExclusion(fixture.query, "Budget", "0", "neighborhood", "Riverside")!;
    const lines = out.split("\n");
    expect(lines[0]).toMatch(/^MATCH \(a:PetStore:Complaints\)/);
    expect(lines[1]).toBe("WHERE NOT b.neighborhood IN ['Riverside']");
    expect(lines[2]).toMatch(/^OPTIONAL MATCH/);
  });

  it("puts an OPTIONAL MATCH-bound node's exclusion on that OPTIONAL MATCH", () => {
    const out = injectExclusion(fixture.query, "BuildingPerm", "0", "address", "2 Oak Ave")!;
    const lines = out.split("\n");
    expect(lines[1]).toMatch(/^OPTIONAL MATCH \(b\)-\[rPermits/);
    expect(lines[2]).toBe("WHERE NOT mBuildingPerm.address IN ['2 Oak Ave']");
    expect(lines[3]).toMatch(/^OPTIONAL MATCH \(mBuildingPerm\)/);
  });

  it("de-duplicates the IN list when it extends it", () => {
    const query = "MATCH (a:Pets)\nWHERE NOT a.id IN [20001, 20002, 20001]\nRETURN a";
    expect(injectExclusion(query, "Pets", "0", "id", 20002)).toBe(
      "MATCH (a:Pets)\nWHERE NOT a.id IN [20001, 20002]\nRETURN a",
    );
    expect(injectExclusion(query, "Pets", "0", "id", 20003)).toBe(
      "MATCH (a:Pets)\nWHERE NOT a.id IN [20001, 20002, 20003]\nRETURN a",
    );
  });

  it("keeps a quoted value holding a comma as one item", () => {
    const query = "MATCH (a:Pets)\nWHERE NOT a.name IN ['Smith, J']\nRETURN a";
    expect(injectExclusion(query, "Pets", "0", "name", "Smith, J")).toBe(query);
  });

  it("joins an existing WHERE with AND, parenthesising an OR so the exclusion covers it", () => {
    expect(
      injectExclusion("MATCH (a:Pets) WHERE a.x = 1 OR a.y = 2 RETURN a", "Pets", "7", null, null),
    ).toBe("MATCH (a:Pets) WHERE (a.x = 1 OR a.y = 2)\nAND NOT id(a) IN [7] RETURN a");
  });

  it("ignores a MATCH inside an EXISTS subquery when finding the clause", () => {
    const query =
      "MATCH (a:Pets) WHERE EXISTS { MATCH (a)-[:OWNS]->(t:Toys) } OPTIONAL MATCH (a)-[:HAS]->(b:Vets) RETURN a, b";
    expect(injectExclusion(query, "Vets", "5", null, null)).toBe(
      "MATCH (a:Pets) WHERE EXISTS { MATCH (a)-[:OWNS]->(t:Toys) } OPTIONAL MATCH (a)-[:HAS]->(b:Vets)\nWHERE NOT id(b) IN [5] RETURN a, b",
    );
  });
});
