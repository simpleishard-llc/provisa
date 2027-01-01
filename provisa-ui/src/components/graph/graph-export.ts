// Copyright (c) 2026 Kenneth Stott
// Canary: 80ba4c56-0c4e-4949-a66a-731b71319aab
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { isRdfCell, refusalText } from "./sparql";
import { INJECTED_PROPS, type GNode, type GEdge } from "./graph-model";

function _exportableProps(props: Record<string, unknown>): Record<string, unknown> {
  return Object.fromEntries(Object.entries(props).filter(([k]) => !INJECTED_PROPS.has(k)));
}

export interface Neo4jConnection {
  url: string;
  username: string;
  password: string;
  database: string;
}

/** A property whose value Neo4j has no type for, so it is written as its text. */
export interface KeptAsText {
  on: string;
  property: string;
  reason: string;
}

/** The graph as both exports send it; the server writes the Cypher of either (REQ-713). */
export function graphBody(nodes: GNode[], edges: GEdge[]) {
  return {
    nodes: nodes.map((n) => ({
      id: n.id,
      label: n.label,
      tableLabel: n.tableLabel,
      properties: _exportableProps(n.properties),
    })),
    edges: edges.map((e) => ({
      id: e.identity,
      start: e.start,
      end: e.end,
      type: e.type,
      properties: e.properties,
      startNodeLabel: e.startNode.tableLabel,
      endNodeLabel: e.endNode.tableLabel,
      startLabel: e.startNode.label,
      endLabel: e.endNode.label,
    })),
  };
}

async function _post<T>(path: string, body: unknown): Promise<T> {
  const res = await fetch(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!res.ok) throw new Error(await refusalText(res));
  return res.json() as Promise<T>;
}

export function fetchCypherScript(
  nodes: GNode[],
  edges: GEdge[],
): Promise<{ script: string; kept_as_text: KeptAsText[] }> {
  return _post("/data/neo4j-export/script", graphBody(nodes, edges));
}

export function exportToNeo4j(
  nodes: GNode[],
  edges: GEdge[],
  conn: Neo4jConnection,
): Promise<{ imported: number; errors: string[]; kept_as_text: KeptAsText[] }> {
  return _post("/data/neo4j-export", { ...conn, ...graphBody(nodes, edges) });
}

export function downloadBlob(blob: Blob, filename: string) {
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  a.click();
  URL.revokeObjectURL(url);
}

export function toCSV(columns: string[], rows: Record<string, unknown>[]): string {
  const esc = (v: unknown) => {
    // An RDF term (a SPARQL answer's) is written whole: the IRI, never its compacted form.
    const s =
      v === null || v === undefined
        ? ""
        : isRdfCell(v)
          ? v.value
          : typeof v === "object"
            ? JSON.stringify(v)
            : String(v);
    return s.includes(",") || s.includes('"') || s.includes("\n")
      ? `"${s.replace(/"/g, '""')}"`
      : s;
  };
  return [
    columns.map(esc).join(","),
    ...rows.map((r) => columns.map((c) => esc(r[c])).join(",")),
  ].join("\n");
}
