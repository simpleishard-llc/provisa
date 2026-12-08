// Copyright (c) 2026 SimpleIsHard LLC
// Canary: 9b2d7e41-5c3a-4f86-a0e9-1d64c8b7f325
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2141 (amended 2026-12-07, "name is an identifier"): the one rule for a table's identifiers,
// the columns its Class holds. A key: the primary key, an alternate key, or the column of a
// single-column unique constraint. An identifier: a column carrying the identifier tag (a soft
// identifier), which is no key. (Amended 2026-12-07, PROJECTIONS AND DEMO GROUNDING) a view's
// column projecting a key of the table it reads unchanged is a key of the view: the server derives
// it from the view's lineage (projected_keys) and lists it as isProjectedKey, so the UI derives no
// lineage. The server states the same rule as table_identifiers
// (provisa/core/class_identifiers.py).

import { columnKey } from "./claimColumns";

/** The system tag whose assignment to a column makes it a soft identifier of its table's Class. */
export const IDENTIFIER_TAG = "identifier";

export type IdentifierKind = "key" | "identifier";

interface IdentifiedTable {
  id: number;
  columns?:
    | {
        columnName: string;
        isPrimaryKey?: boolean;
        isAlternateKey?: boolean;
        isProjectedKey?: boolean;
      }[]
    | null;
  uniqueConstraints?: { columns: string[] }[] | null;
}

interface ColumnTag {
  tagId: string;
  objectType: string;
  tableId?: number | null;
  columnName?: string | null;
}

/** Each identifier column of ``tables`` (by columnKey) with its kind. */
export function tableIdentifiers(
  tables: readonly IdentifiedTable[],
  tagAssignments: readonly ColumnTag[],
): Map<string, IdentifierKind> {
  const out = new Map<string, IdentifierKind>();
  for (const a of tagAssignments)
    if (
      a.objectType === "column" &&
      a.tagId.split(":")[0] === IDENTIFIER_TAG &&
      a.tableId != null &&
      a.columnName != null
    )
      out.set(columnKey(a.tableId, a.columnName), "identifier");
  for (const tb of tables) {
    for (const c of tb.columns ?? [])
      if (c.isPrimaryKey || c.isAlternateKey || c.isProjectedKey)
        out.set(columnKey(tb.id, c.columnName), "key");
    for (const u of tb.uniqueConstraints ?? [])
      if (u.columns.length === 1) out.set(columnKey(tb.id, u.columns[0]), "key");
  }
  return out;
}

/** How a class term holds an identifier column (REQ-2141 amended 2026-12-07, "pet_name"): a key;
 * an identifier of one of the class's own tables; or an identifier of any other table, a ref to
 * the class (visits.pet_name on "pet"). A term grounding no table holds a plain identifier. */
export type HeldKind = "key" | "identifier" | "identifierRef";

/** How a term grounded in ``classTables`` holds a column of ``tableId`` whose kind is ``kind``. */
export function heldKind(
  kind: IdentifierKind,
  tableId: number,
  classTables: readonly number[],
): HeldKind {
  if (kind === "key") return "key";
  return classTables.length === 0 || classTables.includes(tableId) ? "identifier" : "identifierRef";
}
