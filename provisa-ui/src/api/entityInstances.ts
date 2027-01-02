// Copyright (c) 2026 Kenneth Stott
// Canary: a8f602ad-a37d-4e6f-a5b1-a493103231f9
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2281 (amended 2026-12-03, ENTITY MAP AND INSTANCE GRAPH): the instance graph's reads -- one
// hub row and its neighbours, a hop at a time. A row is found by the server
// (provisa/api/admin/entity_graph_router.py); every hop is a Cypher query over the entity graph
// (POST /data/cypher), run under the reader's rights: an edge type the reader's graph does not serve
// (/data/graph-schema) is never asked for, so a node or an edge it may not read is never shown.

import { requestFailed, serverMessage } from "../i18n/serverMessage";
import { fetchEntities } from "./entities";

const API_BASE = import.meta.env.VITE_API_BASE || "";

/** The name every domain's edge table is registered under (provisa/entities/served.py EDGE_TABLE). */
const EDGE_TABLE = "entity_edges";
/** The neighbours one read of a hop answers with; "more" reads the next. */
export const HOP_PAGE = 50;
/** The individual edges one read of a collapsed edge answers with. */
export const EDGE_PAGE = 20;

/** An entity's hub as the reader's graph serves it: its label, and the properties its key and its
 * display name are served under (the deployment's naming convention spells them). */
export interface Hub {
  entity: string;
  /** The domains of its class term, which the navbar's Domains filter narrows by. */
  domains: string[];
  label: string;
  key: string;
  name: string;
  properties: string[];
}

/** An edge type the reader's graph serves between two hubs, with its edges' attributes. */
export interface HubEdge {
  type: string;
  from: string;
  to: string;
  properties: string[];
}

export interface HubGraph {
  hubs: Hub[];
  edges: HubEdge[];
}

export interface HubRow {
  entity: string;
  key: string;
  name: string | null;
}

/** One way out of a hub row: an edge type, walked along its direction or against it. */
export interface Branch {
  edge: HubEdge;
  way: "out" | "in";
}

/** A neighbour, with how many parallel edges reach it. */
export interface Neighbour {
  row: HubRow;
  edges: number;
}

async function answer<T>(op: string, resp: Response): Promise<T> {
  if (!resp.ok) {
    const body = await resp.json().catch(() => ({ detail: resp.statusText }));
    throw new Error(serverMessage(body, requestFailed(op, resp.status)));
  }
  return resp.json() as Promise<T>;
}

async function cypher(
  op: string,
  query: string,
  variables: Record<string, string>,
): Promise<Record<string, unknown>[]> {
  const body = await answer<{ rows: Record<string, unknown>[] }>(
    op,
    await fetch(`${API_BASE}/data/cypher`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ query, variables }),
    }),
  );
  return body.rows;
}

const norm = (name: string) => name.replace(/_/g, "").toLowerCase();

/** The property a label serves ``column`` under. */
function propertyOf(label: string, properties: string[], column: string): string {
  const found = properties.filter((p) => norm(p) === norm(column));
  if (found.length !== 1)
    throw new Error(`${label} serves ${found.length} properties for ${column}, not one`);
  return found[0];
}

/** The hubs and the edge types between them that the reader's graph serves. An entity whose hub is
 * not built, or not the reader's to read, has no label and is left out. */
export async function fetchHubGraph(): Promise<HubGraph> {
  const [{ entities }, schema] = await Promise.all([
    fetchEntities(),
    fetch(`${API_BASE}/data/graph-schema`).then((r) =>
      answer<{
        node_labels: { label: string; table_id: number; properties: string[] }[];
        relationship_types: {
          type: string;
          source: string;
          target: string;
          junction_table_name: string | null;
          properties: string[];
        }[];
      }>("fetchHubGraph", r),
    ),
  ]);
  const hubs = entities.flatMap((e): Hub[] => {
    const served = schema.node_labels.find((n) => n.table_id === e.hub_table_id);
    if (served === undefined) return [];
    const { label, properties } = served;
    return [
      {
        entity: e.name,
        domains: e.domains,
        label,
        key: propertyOf(label, properties, "hub_key"),
        name: propertyOf(label, properties, "display_name"),
        properties,
      },
    ];
  });
  const entityOf = new Map(hubs.map((h) => [h.label, h.entity]));
  // Two domains stating one type between the same entities are one type to a walk (rule 3).
  const edges = new Map<string, HubEdge>();
  for (const r of schema.relationship_types) {
    const [from, to] = [entityOf.get(r.source), entityOf.get(r.target)];
    if (r.junction_table_name !== EDGE_TABLE || from === undefined || to === undefined) continue;
    edges.set(`${r.type}|${from}|${to}`, { type: r.type, from, to, properties: r.properties });
  }
  return { hubs, edges: [...edges.values()] };
}

export function hubOf(graph: HubGraph, entity: string): Hub {
  const hub = graph.hubs.find((h) => h.entity === entity);
  if (hub === undefined) throw new Error(`the reader's graph serves no hub of ${entity}`);
  return hub;
}

/** Every way out of a hub row of ``entity``; a type between two rows of it is walked both ways. */
export function branchesOf(graph: HubGraph, entity: string): Branch[] {
  return graph.edges.flatMap((edge) => [
    ...(edge.from === entity ? [{ edge, way: "out" as const }] : []),
    ...(edge.to === entity ? [{ edge, way: "in" as const }] : []),
  ]);
}

/** The hub rows of ``entity`` whose name, alias or identifier ``text`` finds. */
export async function findHubRows(
  entity: string,
  text: string,
): Promise<{ rows: HubRow[]; more: boolean }> {
  const found = await answer<{
    rows: { hub_key: string; display_name: string | null }[];
    more: boolean;
  }>(
    "findHubRows",
    await fetch(
      `${API_BASE}/admin/entity-graph/rows?${new URLSearchParams({ entity, q: text }).toString()}`,
    ),
  );
  return {
    rows: found.rows.map((r) => ({ entity, key: r.hub_key, name: r.display_name })),
    more: found.more,
  };
}

/** One hub row's properties as the reader reads them; null where no row it may read has the key. */
export async function fetchHubRow(
  graph: HubGraph,
  entity: string,
  key: string,
): Promise<Record<string, unknown> | null> {
  const hub = hubOf(graph, entity);
  const returned = hub.properties.map((p) => `n.${p} AS ${p}`).join(", ");
  const rows = await cypher(
    "fetchHubRow",
    `MATCH (n:${hub.label}) WHERE n.${hub.key} = $key RETURN ${returned}`,
    { key },
  );
  return rows.length === 0 ? null : rows[0];
}

/** The pattern a branch walks, its near end ``a`` and its far end ``b``. */
const patternOf = (near: Hub, far: Hub, { edge, way }: Branch): string =>
  way === "out"
    ? `(a:${near.label})-[r:${edge.type}]->(b:${far.label})`
    : `(b:${far.label})-[r:${edge.type}]->(a:${near.label})`;

/** The next page of ``branch``'s neighbours of a hub row, past the first ``skip``. Parallel edges to
 * one neighbour are one, with their count. */
export async function fetchNeighbours(
  graph: HubGraph,
  row: HubRow,
  branch: Branch,
  skip: number,
): Promise<{ neighbours: Neighbour[]; more: boolean }> {
  const near = hubOf(graph, row.entity);
  const far = hubOf(graph, branch.way === "out" ? branch.edge.to : branch.edge.from);
  const rows = await cypher(
    "fetchNeighbours",
    `MATCH ${patternOf(near, far, branch)} WHERE a.${near.key} = $key ` +
      `RETURN b.${far.key} AS neighbour_key, b.${far.name} AS neighbour_name, count(r) AS edge_count ` +
      `ORDER BY neighbour_name, neighbour_key SKIP ${skip} LIMIT ${HOP_PAGE + 1}`,
    { key: row.key },
  );
  return {
    neighbours: rows.slice(0, HOP_PAGE).map((r) => ({
      row: {
        entity: far.entity,
        key: r.neighbour_key as string,
        name: r.neighbour_name as string | null,
      },
      edges: Number(r.edge_count),
    })),
    more: rows.length > HOP_PAGE,
  };
}

/** One of a collapsed edge's own edges (REQ-2281 rule 4): its properties, the table relationship it
 * comes from (null where the reader reaches none: a text mention's, or another domain's), and a
 * junction row's attributes, named by table and column. */
export interface EdgeFacts {
  values: Record<string, unknown>;
  relationship: { id: string; alias: string | null } | null;
  attributes: Record<string, unknown>[];
}

/** What each of ``rows`` (edges of type ``edge``, as read) comes from, with its attributes: read
 * now, under the reader's rights. */
async function describeEdges(
  edge: HubEdge,
  rows: Record<string, unknown>[],
): Promise<EdgeFacts[]> {
  if (rows.length === 0) return [];
  const [ref, row] = ["source_ref", "source_row"].map((c) =>
    propertyOf(edge.type, edge.properties, c),
  );
  const { edges } = await answer<{
    edges: {
      relationship_id: string | null;
      relationship: string | null;
      attributes: Record<string, unknown>[];
    }[];
  }>(
    "describeEdges",
    await fetch(`${API_BASE}/admin/entity-graph/edges`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        edges: rows.map((r) => ({ source_ref: r[ref], source_row: r[row] })),
      }),
    }),
  );
  return rows.map((values, i) => ({
    values,
    relationship:
      edges[i].relationship_id === null
        ? null
        : { id: edges[i].relationship_id, alias: edges[i].relationship },
    attributes: edges[i].attributes,
  }));
}

/** The next page of the individual edges of type ``edge`` from one hub row to another, each with its
 * relationship and attributes, past the first ``skip``. */
export async function fetchEdges(
  graph: HubGraph,
  edge: HubEdge,
  from: string,
  to: string,
  skip: number,
): Promise<{ edges: EdgeFacts[]; more: boolean }> {
  const [a, b] = [hubOf(graph, edge.from), hubOf(graph, edge.to)];
  const returned = edge.properties.map((p) => `r.${p} AS ${p}`).join(", ");
  const rows = await cypher(
    "fetchEdges",
    `MATCH (a:${a.label})-[r:${edge.type}]->(b:${b.label}) ` +
      `WHERE a.${a.key} = $fromKey AND b.${b.key} = $toKey ` +
      `RETURN ${returned} ORDER BY ${edge.properties.join(", ")} SKIP ${skip} LIMIT ${EDGE_PAGE + 1}`,
    { fromKey: from, toKey: to },
  );
  return {
    edges: await describeEdges(edge, rows.slice(0, EDGE_PAGE)),
    more: rows.length > EDGE_PAGE,
  };
}
