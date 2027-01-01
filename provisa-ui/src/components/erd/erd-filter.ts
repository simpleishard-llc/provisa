// Copyright (c) 2026 Kenneth Stott
// Canary: a662e553-1959-4fe4-82a4-355080835727
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2368: the ERD's filter, the list pages' search (REQ-2143's web-search syntax) over each
// table's name, alias, domain, source, schema and tags. It narrows which tables are drawn; the
// graph's node cap counts what remains. REQ-2459: in Entities it finds an entity by its name too, and
// an entity found, by name or by one of its tables, is drawn whole.

import { catalogTableName } from "../../naming";
import { matchesSearch, searchItems } from "../../lib/searchItems";
import type { EntityTables } from "../../api/entities";
import type { ListedTable, TagAssignment } from "../../types/admin";

/** The tags on each table, by table id: its own and its columns'. */
export function tagsByTable(assignments: TagAssignment[]): Map<number, string[]> {
  const out = new Map<number, string[]>();
  for (const a of assignments) {
    if (a.tableId == null) continue;
    const held = out.get(a.tableId);
    if (held === undefined) out.set(a.tableId, [a.tagId]);
    else if (!held.includes(a.tagId)) held.push(a.tagId);
  }
  return out;
}

/** The tables the filter keeps: every one for an empty filter. */
export function erdFilterTables(
  tables: ListedTable[],
  query: string,
  tags: Map<number, string[]>,
  /** What the Entities view draws as one; null in Tables. */
  sets: EntityTables | null,
): ListedTable[] {
  const groups = searchItems(query);
  if (groups.length === 0) return tables;
  const found = tables.filter((t) =>
    matchesSearch(
      [
        t.tableName,
        t.alias,
        catalogTableName(t),
        t.domainId,
        t.sourceId,
        t.schemaName,
        ...(tags.get(t.id) ?? []),
      ],
      groups,
    ),
  );
  if (sets === null) return found;
  const kept = new Set(found.map((t) => t.id));
  for (const e of sets.entities) {
    const held = e.hub_table_id === null ? e.tables : [...e.tables, e.hub_table_id];
    if (matchesSearch([e.name], groups) || held.some((id) => kept.has(id)))
      for (const id of held) kept.add(id);
  }
  return tables.filter((t) => kept.has(t.id));
}
