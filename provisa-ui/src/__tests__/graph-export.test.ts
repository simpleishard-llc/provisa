// Copyright (c) 2026 Kenneth Stott
// Canary: 4e79abdd-d659-4749-8f6e-d64c1a709251
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { exportToNeo4j, fetchCypherScript } from "../components/graph/graph-export";
import type { GNode, GEdge } from "../components/graph/graph-model";

const nodeA: GNode = {
  id: 1,
  label: "Person",
  tableLabel: "persons",
  properties: { name: "Alice" },
};
const nodeB: GNode = { id: 2, label: "Person", tableLabel: "persons", properties: { name: "Bob" } };

const edge: GEdge = {
  identity: "e1",
  start: 1,
  end: 2,
  type: "KNOWS",
  properties: { since: "2020-01-01" },
  startNode: nodeA,
  endNode: nodeB,
};

const asker = { roleHeader: "analyst", domains: null };
const conn = { url: "http://neo4j:7474", username: "neo4j", password: "pw", database: "neo4j" };

// The Cypher itself is written by the server, for both exports (tests/unit/test_neo4j_statements.py).
describe("the Neo4j exports", () => {
  let sent: { url: string; body: Record<string, unknown> }[];
  let answer: Response;

  beforeEach(() => {
    sent = [];
    answer = new Response(JSON.stringify({ script: "// s", kept_as_text: [] }));
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init: RequestInit) => {
        sent.push({ url, body: JSON.parse(init.body as string) });
        return answer;
      }),
    );
  });
  afterEach(() => vi.unstubAllGlobals());

  it("send one graph: each relationship with its identity, its properties and its ends", async () => {
    const back: GEdge = { ...edge, identity: "e2", properties: { since: "2021-01-01" } };
    await fetchCypherScript({ nodes: [nodeA, nodeB], edges: [edge, back] }, asker);
    const { nodes, edges } = sent[0].body;
    const ends = {
      start: 1,
      end: 2,
      type: "KNOWS",
      startNodeLabel: "persons",
      endNodeLabel: "persons",
      startLabel: "Person",
      endLabel: "Person",
    };
    expect(edges).toEqual([
      { id: "e1", properties: { since: "2020-01-01" }, ...ends },
      { id: "e2", properties: { since: "2021-01-01" }, ...ends },
    ]);
    expect(nodes).toEqual([nodeA, nodeB]);

    answer = new Response(JSON.stringify({ imported: 4, errors: [], kept_as_text: [] }));
    await exportToNeo4j({ nodes: [nodeA, nodeB], edges: [edge, back] }, conn, asker);
    expect(sent.map((s) => s.url)).toEqual(["/data/neo4j-export/script", "/data/neo4j-export"]);
    expect(sent[1].body).toEqual({ ...conn, nodes, edges });
  });

  it("send no relationship when there is none", async () => {
    await fetchCypherScript({ nodes: [nodeA], edges: [] }, asker);
    expect(sent[0].body.edges).toEqual([]);
  });

  it("filter internal provisa node properties", async () => {
    const nodeWithInternals: GNode = {
      id: 3,
      label: "Person",
      tableLabel: "persons",
      properties: { name: "Carol", degIn: 5, degOut: 3, degTotal: 8, scl1: 0.5, l1Cluster: "A" },
    };
    await fetchCypherScript({ nodes: [nodeWithInternals], edges: [] }, asker);
    expect(sent[0].body.nodes).toEqual([{ ...nodeWithInternals, properties: { name: "Carol" } }]);
  });

  it("say the server's reason when it refuses", async () => {
    answer = new Response(JSON.stringify({ detail: "Neo4j authentication failed" }), {
      status: 401,
      headers: { "content-type": "application/json" },
    });
    await expect(exportToNeo4j({ nodes: [nodeA], edges: [] }, conn, asker)).rejects.toThrow(
      "Neo4j authentication failed",
    );
  });
});
