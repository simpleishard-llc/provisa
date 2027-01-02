// Copyright (c) 2026 Kenneth Stott
// Canary: 80ba4c56-0c4e-4949-a66a-731b71319aab
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { cypherError } from "./frameStatements";
import { isRdfCell } from "./sparql";
import { selectedDomainsQuery } from "../../api/selectedDomains";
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

/** What is exported: what is drawn, or what the server reads itself, whole (REQ-713): a query's
 * answer, or the graph session. */
export type Neo4jSource =
  | { nodes: GNode[]; edges: GEdge[] }
  | { read: "query"; query: string; variables: Record<string, unknown> }
  | { read: "session" };

/** Who asks for an export, and what stops it. */
export interface Neo4jAsker {
  roleHeader: string | undefined;
  /** The domain filter's selection, which a query's wildcards reach, as when it was run. */
  domains: ReadonlySet<string> | null;
  signal?: AbortSignal;
}

/** What is drawn as both exports send it; the server writes the Cypher of either (REQ-713). */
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

const _sourceBody = (source: Neo4jSource) =>
  "read" in source ? source : graphBody(source.nodes, source.edges);

async function _post<T>(path: string, body: unknown, asker: Neo4jAsker): Promise<T> {
  const headers: Record<string, string> = { "Content-Type": "application/json" };
  if (asker.roleHeader) headers["X-Provisa-Role"] = asker.roleHeader;
  const res = await fetch(`${path}${selectedDomainsQuery(asker.domains)}`, {
    method: "POST",
    headers,
    body: JSON.stringify(body),
    signal: asker.signal,
  });
  if (!res.ok) {
    const text = await res.text();
    if (!res.headers.get("content-type")?.includes("json")) throw new Error(text); // a proxy's page
    const { error, violations = [] } = cypherError(JSON.parse(text), res.status);
    throw new Error([error, ...violations].join("\n"));
  }
  return res.json() as Promise<T>;
}

export function fetchCypherScript(
  source: Neo4jSource,
  asker: Neo4jAsker,
): Promise<{ script: string; kept_as_text: KeptAsText[] }> {
  return _post("/data/neo4j-export/script", _sourceBody(source), asker);
}

export function exportToNeo4j(
  source: Neo4jSource,
  conn: Neo4jConnection,
  asker: Neo4jAsker,
): Promise<{ imported: number; errors: string[]; kept_as_text: KeptAsText[] }> {
  return _post("/data/neo4j-export", { ...conn, ..._sourceBody(source) }, asker);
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
