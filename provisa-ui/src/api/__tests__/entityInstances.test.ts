// Copyright (c) 2026 Kenneth Stott
// Canary: 4d8c2d37-6140-4b9e-b33a-38fd259f72c4
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2281 (amended 2026-12-03): the instance graph's reads: the hubs and edge types the reader's
// graph serves, a hop and an edge as Cypher queries, and a refusal said, never swallowed.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const entities = vi.hoisted(() => ({ fetchEntities: vi.fn() }));
vi.mock("../entities", () => entities);

import {
  EDGE_PAGE,
  HOP_PAGE,
  branchesOf,
  fetchEdges,
  fetchHubGraph,
  fetchHubRow,
  fetchNeighbours,
  findHubRows,
  type HubGraph,
} from "../entityInstances";

const fetchMock = vi.fn();
const reply = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
/** The last /data/cypher request's body. */
const asked = () => {
  const [url, init] = fetchMock.mock.lastCall as [string, RequestInit];
  expect(url).toBe("/data/cypher");
  return JSON.parse(init.body as string) as { query: string; variables: Record<string, string> };
};

beforeEach(() => {
  fetchMock.mockReset();
  vi.stubGlobal("fetch", fetchMock);
});
afterEach(() => vi.unstubAllGlobals());

const customer = {
  entity: "customer",
  domains: ["crm"],
  label: "Entities:Customer",
  key: "hubKey",
  name: "displayName",
  properties: ["hubKey", "displayName"],
};
const company = { ...customer, entity: "company", label: "Entities:Company" };
const worksAt = { type: "WORKS_AT", from: "customer", to: "company", properties: ["score"] };
const childOf = { type: "CHILD_OF", from: "company", to: "company", properties: ["score"] };
const GRAPH: HubGraph = { hubs: [customer, company], edges: [worksAt, childOf] };

describe("the hubs the reader's graph serves", () => {
  it("joins each entity to its hub's label, and keeps the edge tables' types between hubs", async () => {
    entities.fetchEntities.mockResolvedValue({
      entities: [
        { name: "customer", hub_table_id: -1, domains: ["crm"] },
        { name: "company", hub_table_id: -2, domains: ["crm"] },
        // Its hub is not served to the reader: no label, so no records to show.
        { name: "secret", hub_table_id: -3, domains: ["hr"] },
      ],
    });
    const edge = (over: object) => ({
      type: "WORKS_AT",
      source: "Entities:Customer",
      target: "Entities:Company",
      junction_table_name: "entity_edges",
      properties: ["score"],
      ...over,
    });
    fetchMock.mockResolvedValue(
      reply({
        node_labels: [
          { label: "Entities:Customer", table_id: -1, properties: ["hubKey", "displayName"] },
          { label: "Entities:Company", table_id: -2, properties: ["hubKey", "displayName"] },
          { label: "Crm:Order", table_id: 9, properties: ["id"] },
        ],
        relationship_types: [
          edge({}),
          // The same type stated by another domain is one type to a walk.
          edge({}),
          edge({ type: "CHILD_OF", source: "Entities:Company" }),
          // A join of two tables is no entity edge.
          edge({ type: "PLACED", target: "Crm:Order", junction_table_name: null }),
        ],
      }),
    );
    expect(await fetchHubGraph()).toEqual(GRAPH);
  });

  it("walks a type along its direction or against it, and one between two rows both ways", () => {
    expect(branchesOf(GRAPH, "customer")).toEqual([{ edge: worksAt, way: "out" }]);
    expect(branchesOf(GRAPH, "company")).toEqual([
      { edge: worksAt, way: "in" },
      { edge: childOf, way: "out" },
      { edge: childOf, way: "in" },
    ]);
  });
});

describe("a hop", () => {
  it("reads a row's neighbours one hop out with their edges counted", async () => {
    fetchMock.mockResolvedValue(
      reply({ rows: [{ neighbour_key: "c1", neighbour_name: "Acme", edge_count: 3 }] }),
    );
    const row = { entity: "customer", key: "k1", name: "Bob" };
    expect(await fetchNeighbours(GRAPH, row, { edge: worksAt, way: "out" }, 0)).toEqual({
      neighbours: [{ row: { entity: "company", key: "c1", name: "Acme" }, edges: 3 }],
      more: false,
    });
    expect(asked()).toEqual({
      query:
        "MATCH (a:Entities:Customer)-[r:WORKS_AT]->(b:Entities:Company) WHERE a.hubKey = $key " +
        "RETURN b.hubKey AS neighbour_key, b.displayName AS neighbour_name, count(r) AS edge_count " +
        "ORDER BY neighbour_name, neighbour_key SKIP 0 LIMIT 51",
      variables: { key: "k1" },
    });
  });

  it("walks an incoming type from its far end, and says when there are more", async () => {
    const rows = Array.from({ length: HOP_PAGE + 1 }, (_, i) => ({
      neighbour_key: `k${i}`,
      neighbour_name: null,
      edge_count: 1,
    }));
    fetchMock.mockResolvedValue(reply({ rows }));
    const row = { entity: "company", key: "c1", name: "Acme" };
    const page = await fetchNeighbours(GRAPH, row, { edge: worksAt, way: "in" }, 50);
    expect(page.more).toBe(true);
    expect(page.neighbours).toHaveLength(HOP_PAGE);
    expect(page.neighbours[0].row).toEqual({ entity: "customer", key: "k0", name: null });
    expect(asked().query).toContain(
      "MATCH (b:Entities:Customer)-[r:WORKS_AT]->(a:Entities:Company) WHERE a.hubKey = $key",
    );
    expect(asked().query).toContain("SKIP 50 LIMIT 51");
  });

  it("says what refused it", async () => {
    fetchMock.mockResolvedValue(reply({ detail: "no such label" }, 400));
    const row = { entity: "customer", key: "k1", name: "Bob" };
    await expect(fetchNeighbours(GRAPH, row, { edge: worksAt, way: "out" }, 0)).rejects.toThrow(
      "no such label",
    );
  });
});

it("lists a collapsed edge's own edges with what each comes from, a page at a time", async () => {
  const edge = { ...worksAt, properties: ["score", "sourceRef", "sourceRow"] };
  fetchMock.mockResolvedValueOnce(
    reply({
      rows: Array.from({ length: EDGE_PAGE + 1 }, (_, i) => ({
        score: 1,
        sourceRef: "jobs#held",
        sourceRow: `r${i}`,
      })),
    }),
  );
  fetchMock.mockResolvedValueOnce(
    reply({
      edges: Array.from({ length: EDGE_PAGE }, (_, i) =>
        i === 0
          ? {
              relationship_id: "held",
              relationship: "HELD",
              attributes: [{ "jobs.salary": 120 }],
            }
          : { relationship_id: null, relationship: null, attributes: [] },
      ),
    }),
  );
  const page = await fetchEdges(GRAPH, edge, "k1", "c1", 20);
  expect(page.more).toBe(true);
  expect(page.edges).toHaveLength(EDGE_PAGE);
  expect(page.edges[0]).toEqual({
    values: { score: 1, sourceRef: "jobs#held", sourceRow: "r0" },
    relationship: { id: "held", alias: "HELD" },
    attributes: [{ "jobs.salary": 120 }],
  });
  expect(page.edges[1].relationship).toBeNull();
  const [[, read], [url, described]] = fetchMock.mock.calls as [string, RequestInit][];
  expect(JSON.parse(read.body as string)).toEqual({
    query:
      "MATCH (a:Entities:Customer)-[r:WORKS_AT]->(b:Entities:Company) " +
      "WHERE a.hubKey = $fromKey AND b.hubKey = $toKey " +
      "RETURN r.score AS score, r.sourceRef AS sourceRef, r.sourceRow AS sourceRow " +
      "ORDER BY score, sourceRef, sourceRow SKIP 20 LIMIT 21",
    variables: { fromKey: "k1", toKey: "c1" },
  });
  // Only the edges shown are asked about.
  expect(url).toBe("/admin/entity-graph/edges");
  const asking = JSON.parse(described.body as string) as { edges: unknown[] };
  expect(asking.edges).toHaveLength(EDGE_PAGE);
  expect(asking.edges[0]).toEqual({ source_ref: "jobs#held", source_row: "r0" });
});

it("reads one row's properties, null where the reader may read no such row", async () => {
  fetchMock.mockResolvedValueOnce(reply({ rows: [{ hubKey: "k1", displayName: "Bob" }] }));
  expect(await fetchHubRow(GRAPH, "customer", "k1")).toEqual({ hubKey: "k1", displayName: "Bob" });
  expect(asked().query).toBe(
    "MATCH (n:Entities:Customer) WHERE n.hubKey = $key " +
      "RETURN n.hubKey AS hubKey, n.displayName AS displayName",
  );
  fetchMock.mockResolvedValueOnce(reply({ rows: [] }));
  expect(await fetchHubRow(GRAPH, "customer", "k9")).toBeNull();
});

it("asks the server for the rows a text finds", async () => {
  fetchMock.mockResolvedValue(
    reply({ rows: [{ hub_key: "k1", display_name: "Bob & Co" }], more: true }),
  );
  expect(await findHubRows("customer", "bob &")).toEqual({
    rows: [{ entity: "customer", key: "k1", name: "Bob & Co" }],
    more: true,
  });
  expect(fetchMock.mock.lastCall?.[0]).toBe("/admin/entity-graph/rows?entity=customer&q=bob+%26");
});
