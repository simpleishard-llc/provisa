// Copyright (c) 2026 Kenneth Stott
// Canary: 2348c9aa-937e-4924-9e76-dee7acb488b8
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2459 (amended 2026-12-24, A TABLE THAT FEEDS AN ENTITY LOOKS DIFFERENT FROM ONE THAT REFERS TO
// IT): what each table and column drawn is to an entity -- a source, whose rows feed its golden
// record, or a reference, which only holds its key. A source is one of the entity's own confirmed
// sources as the server lists them (EntitySource), matched by table id and column name, never
// guessed from a name. It is a fact of an entity and a column together: a table may feed one entity
// and refer to another, and a source table may refer to its own entity (a pet's mother).

import type { TFunction } from "i18next";
import type { EntitySource, EntitySummary } from "../../api/entities";
import type { GraphData, GraphEdge } from "./graphModel";
import { termNode } from "./ontologyData";

/** An entity's confirmed sources, and how many more it has in domains the reader has no access to:
 * the server counts those and does not name them. */
interface EntitySources {
  readonly named: readonly EntitySource[];
  readonly hidden: number;
}

/** Each entity's sources, by its term's node id; an entity not in it was not read. */
export type SourcesByEntity = ReadonlyMap<string, EntitySources>;

/** What a table or a column is to an entity. */
export type Standing = "source" | "reference";

export const sourcesByEntity = (
  entities: readonly Pick<EntitySummary, "term_id" | "sources" | "hidden_sources">[],
): SourcesByEntity =>
  new Map(
    entities.map((e) => [termNode(e.term_id), { named: e.sources, hidden: e.hidden_sources }]),
  );

const tableNode = (s: EntitySource) => `t:${s.table_id}`;
export const sourceColumnNode = (s: EntitySource) => `c:${s.table_id}:${s.column_name}`;

/** What the line ``e`` from an entity's term to a column (or a table) says of that column: the
 * entity's sources it is, none for a reference. Null for any other line, and for a column that may
 * be one of the entity's hidden sources: the graph draws tables of domains the reader has no access
 * to (a readable table's neighbours, REQ-1132), and what such a table is to the entity is not told. */
export function bindingSources(
  e: GraphEdge,
  sources: SourcesByEntity | null,
): readonly EntitySource[] | null {
  const own = e.kind === "term_binding" ? sources?.get(e.a) : undefined;
  if (own === undefined) return null;
  const fed = own.named.filter((s) => sourceColumnNode(s) === e.b || tableNode(s) === e.b);
  return fed.length === 0 && own.hidden > 0 ? null : fed;
}

/** The roles a column feeds its entity in, each once. */
export const rolesText = (t: TFunction, of: readonly EntitySource[]): string =>
  [...new Set(of.map((s) => s.role))].map((r) => t(`groundingRoles.role.${r}`)).join(", ");

/** What the line ``e`` is called: an entity's source column by its role and a table it is by feeding
 * it, a reference as referring to it (REQ-2459); any other grounding by its name, class, own or ref
 * (REQ-2141); any other line by its label, or its kind. */
export function edgeText(t: TFunction, e: GraphEdge, sources: SourcesByEntity | null): string {
  const fed = bindingSources(e, sources);
  if (fed === null && e.grounding) return t(`glossaryTab.groundingEdge_${e.grounding}`);
  if (fed === null) return e.label ?? t(`graph3d.edge_${e.kind}`);
  if (fed.length === 0) return t("graph3d.refersTo");
  return e.b.startsWith("t:") ? t("graph3d.sourceTable") : rolesText(t, fed);
}

/** Each table of ``data`` that feeds one of ``entities`` (their terms' node ids), or that only
 * refers to one: a column of it, or it itself, is bound to the entity's term and none of it feeds
 * any of them. A table reached through other terms alone is neither, and is not in it; nor is one
 * that may be a hidden source of one of them. */
export function tableStandings(
  data: GraphData,
  sources: SourcesByEntity,
  entities: readonly string[],
): Map<string, Standing> {
  const out = new Map<string, Standing>();
  const parent = new Map(data.nodes.map((n) => [n.id, n.type === "table" ? n.id : n.parent]));
  const untold = new Set<string>();
  for (const e of data.edges) {
    if (e.kind !== "term_binding" || !entities.includes(e.a) || !sources.has(e.a)) continue;
    const table = parent.get(e.b);
    if (table === undefined) continue;
    if (bindingSources(e, sources) === null) untold.add(table);
    else out.set(table, "reference");
  }
  for (const table of untold) out.delete(table);
  for (const id of entities)
    for (const s of sources.get(id)?.named ?? [])
      if (parent.has(tableNode(s))) out.set(tableNode(s), "source");
  return out;
}
