// Copyright (c) 2026 SimpleIsHard LLC
// Canary: f9b09899-7354-4563-8f17-c2d3eba9286a
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// What a graph's table and column nodes are named by: the name SQL serves each by (naming.ts), its
// alias where one is set, else its registered name. A node's id, never its label, finds it.

import type { ProductInput } from "../../api/lineage";
import {
  catalogTableName,
  modelTableLabel,
  type SqlNamedColumn,
  type SqlNamedTable,
} from "../../naming";

/** A table's own fields that find and name it. */
export const TABLE_NAMES = ["id", "table_name", "alias", "domain_id"];

/** A term's ref's fields that name its column and table. */
export const REF_NAMES = ["domain_id", "table_name", "table_alias", "column_name", "column_alias"];

/** A table node's names: its label, the name SQL serves the table by, and its registered one. */
export const tableNames = (t: SqlNamedTable) => ({
  label: modelTableLabel(t),
  registered: catalogTableName(t),
});

/** A column a term IS, by the names read with the ref. */
interface NamedRef {
  domainId: string;
  tableName: string;
  tableAlias?: string | null;
  columnName: string;
  columnAlias?: string | null;
}

/** A ref's table and column, each by the names read with the ref. */
export const refTable = (r: NamedRef): SqlNamedTable => ({
  domainId: r.domainId,
  tableName: r.tableName,
  alias: r.tableAlias,
});
export const refColumn = (r: NamedRef): SqlNamedColumn => ({
  columnName: r.columnName,
  alias: r.columnAlias,
});

/** REQ-2156: an input as its reader knows it -- a registered table or view by the name SQL
 * serves it by, a member read straight from its source by the source and the names it gives the
 * object. */
export function inputLabel(i: ProductInput): string {
  if (i.kind !== "source")
    return modelTableLabel({ domainId: i.domain_id, tableName: i.table_name, alias: i.alias });
  return sourceObject(i);
}

/** An object read straight from its source, by the names the source gives it: the source, then
 * its schema and table where it has them. */
export function sourceObject(n: {
  source_id?: string | null;
  source_schema?: string | null;
  source_table?: string | null;
}): string {
  const object = [n.source_schema, n.source_table].filter(Boolean).join(".");
  return object ? `${n.source_id} · ${object}` : (n.source_id as string);
}
