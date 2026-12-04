// Copyright (c) 2026 Kenneth Stott
// Canary: 3b7d1e58-a492-4c06-9f2e-6d8c0a5b71e3
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2281 (amended 2026-11-30): the entity graph's reads -- the relationships whose kind yields
// edges (amended 2026-12-01: edges follow from the relationship kind, REQ-2371; amended 2026-12-02:
// each association is an edge under its own name) and what one relationship yields
// (provisa/api/admin/entity_graph_router.py). REQ-2281 rule 11 (amended 2026-12-03): the
// relationship types list and the unification review are retired.

import { requestFailed, serverMessage } from "../i18n/serverMessage";
import type { RelationKind } from "../types/admin";

const API_BASE = import.meta.env.VITE_API_BASE || "";

/** A relationship type entity edges are served under. REQ-2371 (amended 2026-12-02): its name and
 * inverse name are Cypher relationship types, upper snake case: one type read in two
 * directions. */
export interface EdgeType {
  name: string;
  from_entity: string;
  to_entity: string;
  inverse_name: string;
  hierarchical: boolean;
  transitive: boolean;
  description: string | null;
  /** The Cypher type its edges are served under: its name. */
  cypher_type: string;
}

/** How a relationship's edges follow (REQ-2371, amended 2026-12-02): under its own name. */
export type EdgeOrigin = "own";

/** An association relationship whose edges follow from its kind: each source row is one end, the
 * row its column references the other, typed by ``edge_type`` (its own name). */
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
  edge_type: string;
  origin: EdgeOrigin;
  row_entity: string;
  end_entity: string;
}

/** A derived relationship's state: its edges follow under its own name, or its own name also
 * names edges between other entities (a conflict: no edges). */
export type RelationshipEdgeState = "own" | "conflict";

/** An association relationship whose ends resolve to entities, as its form reads it. */
export interface RelationshipEdges {
  relationship_id: string;
  alias: string | null;
  domain_id: string;
  table_id: number;
  table_name: string;
  source_column: string;
  target_table_id: number;
  target_table_name: string;
  target_column: string;
  cardinality: string;
  relation_kind_confirmed: boolean;
  row_entity: string;
  end_entity: string;
  /** Its own type's name and inverse name (null on a name conflict), and its own name. */
  own_type: string | null;
  own_inverse: string | null;
  own_name: string;
  state: RelationshipEdgeState;
  edge_type: string | null;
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
