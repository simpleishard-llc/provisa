// Copyright (c) 2026 Kenneth Stott
// Canary: 13a79993-d251-42c5-8b16-4a7a291df07c
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// A Cypher query holding several statements, answered one result per statement (/data/cypher with
// "results": "each"): each one's drawing, rows, or why it failed, the frame showing one at a time.

import { toResultRedirect } from "../../api/admin";
import i18n from "../../i18n";
import { requestFailed, serverMessage } from "../../i18n/serverMessage";
import { drawnElements } from "./graph-drawing";
import type { FrameData, FrameStatement } from "./graph-model";

/** One statement's entry: the status and body /data/cypher answers it with alone. */
export interface CypherAnswer {
  statement: string;
  status: number;
  body: {
    rows?: Record<string, unknown>[];
    columns?: string[];
    graph_columns?: Record<string, string>;
    provisa_stats?: unknown;
    redirect?: Parameters<typeof toResultRedirect>[0];
  } & CypherErrorBody;
}

/** An error of the graph routes: the app's error body (REQ-778, REQ-1350), with each access
 *  violation listed when the statement was refused for them. */
export interface CypherErrorBody {
  code?: string;
  params?: Record<string, unknown>;
  message?: string;
  detail?: string;
  violations?: { code: string; message: string }[];
  /** The statement wrote model data before it failed, which stays written (REQ-2176). */
  model_part_kept?: boolean;
}

/** What a frame shows of a refused statement: the reason, and each violation under it. */
export function cypherError(
  body: CypherErrorBody,
  status: number,
): { error: string; violations?: string[] } {
  const reason = serverMessage(body, requestFailed("cypher", status));
  // The server's text says it at its end; wording by the error's code does not.
  const error =
    body.model_part_kept && reason !== body.detail
      ? `${reason} ${i18n.t("serverErrors.cypher._modelPartKept")}`
      : reason;
  return body.violations && body.violations.length > 0
    ? { error, violations: body.violations.map((v) => v.message) }
    : { error };
}

type Clusters = Record<string, { scl1: number | null; scl2: number | null; scl3: number | null }>;

export function frameStatement(
  a: CypherAnswer,
  maxNodes: number,
  clusters: Clusters,
): FrameStatement {
  const empty = { nodes: new Map(), edges: new Map(), rows: [], columns: [] };
  if (a.status !== 200)
    return {
      ...empty,
      query: a.statement,
      status: "error",
      ...cypherError(a.body, a.status),
    };
  // A result that returns nodes, relationships or paths is drawn, up to max nodes; one that
  // returns rows only is a table (the server says which, from the translation).
  const { nodes, edges, truncated } = drawnElements(a.body, maxNodes);
  nodes.forEach((node) => {
    const c = clusters[node.label];
    if (c) Object.assign(node.properties, { scl1: c.scl1, scl2: c.scl2, scl3: c.scl3 });
  });
  return {
    query: a.statement,
    status: "done",
    nodes,
    edges,
    rows: a.body.rows ?? [],
    columns: a.body.columns ?? [],
    // REQ-1224: a result over the large-result threshold comes back as a handle to the file it
    // was delivered to, with no rows; the frame says so rather than drawing nothing.
    redirect: a.body.redirect ? toResultRedirect(a.body.redirect) : undefined,
    truncated,
    queryStats: a.body.provisa_stats,
  };
}

/** What the frame shows of one statement: its result, under the frame's own query. */
export function showing(st: FrameStatement): Partial<FrameData> {
  // Every field, so one statement's error or redirect does not stay on another's.
  return {
    status: st.status,
    nodes: st.nodes,
    edges: st.edges,
    rows: st.rows,
    columns: st.columns,
    error: st.error,
    violations: st.violations,
    redirect: st.redirect,
    truncated: st.truncated,
    queryStats: st.queryStats,
    sparqlForm: st.sparqlForm,
    sparqlTriples: st.sparqlTriples,
    sparqlPairing: st.sparqlPairing,
    // A new answer starts over: what was merged into the old one is gone with it.
    sparqlExpansions: undefined,
    sparqlMerge: undefined,
    sparqlDescribed: undefined,
  };
}

/** The label a statement matches first (`Pets` of `MATCH (p:Pets)`), to tell its result apart;
 * null when it names none. */
export function statementName(statement: string): string | null {
  const m = statement.match(/\(\s*\w*\s*:\s*`?([\w]+)`?/);
  return m ? m[1] : null;
}
