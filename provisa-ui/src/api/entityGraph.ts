// Copyright (c) 2026 Kenneth Stott
// Canary: 3b7d1e58-a492-4c06-9f2e-6d8c0a5b71e3
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2281 (amended 2026-11-30): the entity graph's reads -- the relationships stating edges
// (rules 2 and 3, amended 2026-12-03: under the confirmed term edges their kinds give) and what one
// relationship yields
// (provisa/api/admin/entity_graph_router.py). REQ-2281 rule 11 (amended 2026-12-03): the
// relationship types list and the unification review are retired.

import { requestFailed, serverMessage } from "../i18n/serverMessage";
import type { RelationKind } from "../types/admin";

const API_BASE = import.meta.env.VITE_API_BASE || "";

/** A relationship type entity edges are served under. REQ-2281 rule 3 (amended 2026-12-03): a
 * confirmed PART_OF or RELATED_TO term edge's alias, else its type, between one pair of entities;
 * inverse names are retired. */
export interface EdgeType {
  name: string;
  from_entity: string;
  to_entity: string;
  /** A PART_OF term edge's: transitive and acyclic. */
  hierarchical: boolean;
  /** The Cypher type its edges are served under: its name. */
  cypher_type: string;
}

/** How a relationship's edges follow (REQ-2281 rule 3): under a confirmed term edge. */
export type EdgeOrigin = "term_edge";

/** A hierarchical or related relationship stating edges under one confirmed term edge between
 * its ends' entities: each source row is one end, the row its column references the other, typed
 * by ``edge_type`` (the term edge's alias, else its type) from ``from_entity`` to ``to_entity``. */
export interface StatingRelationship {
  id: string;
  relationship_id: string;
  table_id: number;
  table_name: string;
  domain_id: string;
  source_column: string;
  target_table_id: number;
  target_table_name: string;
  target_column: string;
  /** The names SQL serves each end's table and column by; null where none is set. */
  alias: string | null;
  column_alias: string | null;
  target_alias: string | null;
  target_column_alias: string | null;
  edge_type: string;
  from_entity: string;
  to_entity: string;
  hierarchical: boolean;
  term_edge_type: string;
  origin: EdgeOrigin;
  row_entity: string;
  end_entity: string;
}

/** A relationship's state: its edges follow under a confirmed term edge, or none yet. */
export type RelationshipEdgeState = "confirmed" | "unconfirmed";

/** A hierarchical or related relationship whose ends resolve to entities, as its form reads it:
 * the term edge type its kind gives, and the edges it states under confirmed term edges. */
export interface RelationshipEdges {
  relationship_id: string;
  row_entity: string;
  end_entity: string;
  term_edge_type: string;
  state: RelationshipEdgeState;
  edges: { edge_type: string; from_entity: string; to_entity: string }[];
}

async function call<T>(op: string, path: string): Promise<T> {
  const resp = await fetch(`${API_BASE}${path}`);
  if (!resp.ok) {
    const body = await resp.json().catch(() => ({ detail: resp.statusText }));
    throw new Error(serverMessage(body, requestFailed(op, resp.status)));
  }
  return resp.json() as Promise<T>;
}

export const fetchStatingRelationships = () =>
  call<{ relationships: StatingRelationship[]; hidden_count: number }>(
    "fetchStatingRelationships",
    "/admin/entity-graph/stating",
  );

/** What one relationship yields, for its form: its kind, and as a hierarchical or related one
 * whose ends resolve to entities its edges (null otherwise). */
export const fetchRelationshipEdges = (relationshipId: string) =>
  call<{
    relation_kind: RelationKind;
    relation_kind_confirmed: boolean;
    edges: RelationshipEdges | null;
  }>(
    "fetchRelationshipEdges",
    `/admin/entity-graph/relationships/${encodeURIComponent(relationshipId)}`,
  );
