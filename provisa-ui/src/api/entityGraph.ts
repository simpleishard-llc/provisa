// Copyright (c) 2026 Kenneth Stott
// Canary: 3b7d1e58-a492-4c06-9f2e-6d8c0a5b71e3
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2281 (amended 2026-11-30): the entity graph's reads and writes -- the closed list of
// relationship types, and the declarations that registered relationships state edges
// (provisa/api/admin/entity_graph_router.py).

import { requestFailed, serverMessage } from "../i18n/serverMessage";
import type { EntityScan } from "./entities";

const API_BASE = import.meta.env.VITE_API_BASE || "";

/** A relationship type on the closed list. */
export interface EdgeType {
  name: string;
  from_entity: string;
  to_entity: string;
  inverse_name: string;
  hierarchical: boolean;
  transitive: boolean;
  description: string | null;
  /** The Cypher type its edges are served under (PARENT_OF). */
  cypher_type: string;
}

/** A registered relationship declared to state edges: of one type, or of the types its kind
 * column's values map to. Each end resolves to a hub row through its column's grounding role. */
export interface EdgeDeclaration {
  id: number;
  relationship_id: string;
  table_id: number;
  table_name: string;
  domain_id: string;
  source_column: string;
  target_table_id: number;
  target_table_name: string;
  target_column: string;
  edge_type: string | null;
  kind_column: string | null;
  kind_map: Record<string, string> | null;
  valid_from_column: string | null;
  valid_to_column: string | null;
  declared_by: string | null;
  can_withdraw: boolean;
}

/** A registered relationship the caller may declare (or ask to declare) edges of, with its
 * source table's columns (graph_store.declarable_relationships). */
export interface DeclarableRelationship {
  id: string;
  domain_id: string;
  table_id: number;
  table_name: string;
  source_column: string;
  target_table_id: number;
  target_table_name: string;
  target_column: string;
  columns: { name: string; data_type: string | null }[];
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

export const removeEdgeType = (name: string) =>
  call<{ removed: string }>(
    "removeEdgeType",
    `/admin/entity-graph/types/${encodeURIComponent(name)}`,
    { method: "DELETE" },
  );

export const fetchEdgeDeclarations = () =>
  call<{
    declarations: EdgeDeclaration[];
    hidden_count: number;
    relationships: DeclarableRelationship[];
  }>("fetchEdgeDeclarations", "/admin/entity-graph/declarations");

export interface EdgeDeclarationInput {
  relationship_id: string;
  edge_type: string | null;
  kind_column: string | null;
  kind_map: Record<string, string> | null;
}

/** Declared at once ({id, scan}) by a steward of the relationship's source table's domain; else a request ({requested}). */
export const declareEdges = (body: EdgeDeclarationInput) =>
  call<{ id?: number; scan?: EntityScan; requested?: number }>(
    "declareEdges",
    "/admin/entity-graph/declarations",
    json(body),
  );

export const withdrawEdges = (id: number) =>
  call<{ withdrawn: number; scan: EntityScan }>(
    "withdrawEdges",
    `/admin/entity-graph/declarations/${id}`,
    { method: "DELETE" },
  );
