// Copyright (c) 2026 Kenneth Stott
// Canary: 3b7d1e58-a492-4c06-9f2e-6d8c0a5b71e3
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2281 (amended 2026-11-30): the entity graph's reads and writes -- the optional closed list
// of relationship types (REQ-2371, amended 2026-12-02: each association is an edge under its own
// name; a listed type unifies several), the relationships whose kind yields edges (amended 2026-12-01: edges follow
// from the relationship kind, REQ-2371), the entity relationship review and its thresholds
// (provisa/api/admin/entity_graph_router.py).

import { requestFailed, serverMessage } from "../i18n/serverMessage";
import type { EntityScan } from "./entities";
import type { RelationKind } from "../types/admin";

const API_BASE = import.meta.env.VITE_API_BASE || "";

/** A relationship type on the closed list. REQ-2371 (amended 2026-12-02): its name and inverse
 * name are Cypher relationship types, upper snake case (PARENT_OF and CHILD_OF): one type read in
 * two directions. */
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

/** How a relationship's edges follow (REQ-2371, amended 2026-12-02): under its own name (with a
 * unification proposed, or declined), or unified under a listed type automatically by its score or
 * by a steward. */
export type EdgeOrigin = "own" | "review" | "rejected" | "auto" | "accepted";

/** An association relationship whose edges follow from its kind: each source row is one end, the
 * row its column references the other, typed by ``edge_type`` (a type's name or inverse name). */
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

/** The signals a guess is scored by; each null where it was not measured. */
export interface EdgeSignals {
  confidence: number | null;
  domain_fit: number | null;
  shape_fit: number | null;
  resolution: number | null;
  agreement: number | null;
}

export type EdgeReviewState = EdgeOrigin | "conflict";

/** An association relationship whose ends resolve to entities, as the review lists it. */
export interface EdgeReviewItem {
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
  /** The listed types' names (or inverse names) that could unify it. */
  options: string[];
  /** Its own type's name and inverse name (null on a name conflict), and its own name. */
  own_type: string | null;
  own_inverse: string | null;
  own_name: string;
  state: EdgeReviewState;
  edge_type: string | null;
  guess: string | null;
  confidence: number | null;
  guess_error: string | null;
  signals: EdgeSignals | null;
  score: number | null;
  auto_undone: boolean;
  reason: string | null;
}

/** The org's thresholds: at or above auto a guess is applied; below the floor it is not
 * proposed. */
export interface EdgeThresholds {
  auto_threshold: number;
  floor: number;
  can_edit: boolean;
}

export interface EdgeReview {
  items: EdgeReviewItem[];
  applied: EdgeReviewItem[];
  rejected: EdgeReviewItem[];
  typed: EdgeReviewItem[];
  hidden_count: number;
  thresholds: EdgeThresholds;
  types: EdgeType[];
  can_decide: boolean;
}

async function call<T>(op: string, path: string, init?: RequestInit): Promise<T> {
  const resp = await fetch(`${API_BASE}${path}`, {
    ...init,
    headers: init?.body ? { "Content-Type": "application/json" } : undefined,
  });
  if (!resp.ok) {
    const body = await resp.json().catch(() => ({ detail: resp.statusText }));
    throw new Error(serverMessage(body, requestFailed(op, resp.status)));
  }
  return resp.json() as Promise<T>;
}

const json = (body: unknown): RequestInit => ({ method: "POST", body: JSON.stringify(body) });

export const fetchEdgeTypes = () =>
  call<{ can_create: boolean; types: EdgeType[]; scan: EntityScan }>(
    "fetchEdgeTypes",
    "/admin/entity-graph/types",
  );

export const createEdgeType = (body: Omit<EdgeType, "cypher_type">) =>
  call<{ name: string }>("createEdgeType", "/admin/entity-graph/types", json(body));

/** REQ-2371 (amended 2026-12-02): a type's name or inverse name, upper snake case. */
export const EDGE_TYPE_NAME = /^[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)*$/;

export const removeEdgeType = (name: string) =>
  call<{ removed: string }>(
    "removeEdgeType",
    `/admin/entity-graph/types/${encodeURIComponent(name)}`,
    { method: "DELETE" },
  );

export const fetchStatingRelationships = () =>
  call<{ relationships: StatingRelationship[]; hidden_count: number }>(
    "fetchStatingRelationships",
    "/admin/entity-graph/stating",
  );

export const fetchEdgeReview = () =>
  call<EdgeReview>("fetchEdgeReview", "/admin/entity-graph/review");

/** Accept a type for each relationship named (relationship id -> type name or inverse name). */
export const acceptEdgeTypes = (choices: Record<string, string>) =>
  call<{ accepted: string[]; scan: EntityScan }>(
    "acceptEdgeTypes",
    "/admin/entity-graph/review/accept",
    json({ choices }),
  );

export const rejectEdgeRelationships = (relationshipIds: string[], reason: string) =>
  call<{ rejected: string[]; scan: EntityScan }>(
    "rejectEdgeRelationships",
    "/admin/entity-graph/review/reject",
    json({ relationship_ids: relationshipIds, reason }),
  );

export const undoEdgeType = (relationshipId: string) =>
  call<{ undone: string; scan: EntityScan }>(
    "undoEdgeType",
    `/admin/entity-graph/review/${encodeURIComponent(relationshipId)}/undo`,
    json({}),
  );

export const reopenEdgeRelationship = (relationshipId: string) =>
  call<{ reopened: string; scan: EntityScan }>(
    "reopenEdgeRelationship",
    `/admin/entity-graph/review/${encodeURIComponent(relationshipId)}/reopen`,
    json({}),
  );

export const fetchEdgeThresholds = () =>
  call<EdgeThresholds>("fetchEdgeThresholds", "/admin/entity-graph/thresholds");

export const saveEdgeThresholds = (body: { auto_threshold: number; floor: number }) =>
  call<EdgeThresholds>("saveEdgeThresholds", "/admin/entity-graph/thresholds", {
    method: "PUT",
    body: JSON.stringify(body),
  });

/** What one relationship yields, for its form: its kind, and as a hierarchical or related one
 * whose ends resolve to entities its edges or the review it waits in (null otherwise). */
export const fetchRelationshipEdges = (relationshipId: string) =>
  call<{
    relation_kind: RelationKind;
    relation_kind_confirmed: boolean;
    edges: EdgeReviewItem | null;
  }>(
    "fetchRelationshipEdges",
    `/admin/entity-graph/relationships/${encodeURIComponent(relationshipId)}`,
  );
