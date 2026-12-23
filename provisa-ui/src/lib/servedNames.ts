// Copyright (c) 2026 SimpleIsHard LLC
// Canary: fe401dd6-fe52-4f76-b529-c3ad6052034a
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// A table or a column an admin API row names, shown by the name SQL serves it by (naming.ts): its
// alias where one is set, else its registered name. The registered names and ids stay what finds
// the table and the column: links, keys and requests never read a name from here.

import {
  modelColumnName,
  modelTableLabel,
  modelTableName,
  type SqlNamedColumn,
  type SqlNamedTable,
} from "../naming";

/** A table as an admin API row names it. */
export interface TableRowNames {
  domain_id: string;
  table_name: string;
  alias: string | null;
}

/** A column as an admin API row names it. */
export interface ColumnRowNames {
  column_name: string;
  column_alias: string | null;
}

const tableOf = (r: TableRowNames): SqlNamedTable => ({
  domainId: r.domain_id,
  tableName: r.table_name,
  alias: r.alias,
});
const columnOf = (r: ColumnRowNames): SqlNamedColumn => ({
  columnName: r.column_name,
  alias: r.column_alias,
});

/** ``row``'s table, its column alone. */
export const servedTableName = (r: Pick<TableRowNames, "table_name" | "alias">): string =>
  modelTableName({ tableName: r.table_name, alias: r.alias });
export const servedColumnName = (r: ColumnRowNames): string => modelColumnName(columnOf(r));

/** ``domain.table``. */
export const servedTable = (r: TableRowNames): string => modelTableLabel(tableOf(r));

/** ``table.column``. */
export const servedTableColumn = (
  r: Pick<TableRowNames, "table_name" | "alias"> & ColumnRowNames,
): string => `${servedTableName(r)}.${servedColumnName(r)}`;

/** ``domain.table.column``. */
export const servedColumn = (r: TableRowNames & ColumnRowNames): string =>
  `${servedTable(r)}.${servedColumnName(r)}`;
