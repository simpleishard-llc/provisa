// Copyright (c) 2026 Kenneth Stott
// Canary: 223c35a3-0772-4fb6-9511-6d424cc45205
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-826: a column a relationship is keyed on declares its precision and scale. The form that
// declares the key is where a column that has none is given one; saving the relationship saves the
// size on the column's table first.

import { useCallback } from "react";
import { useReadTableDetails, useUpdateTable } from "../../hooks/useTableQueries";
import { serverMessage } from "../../i18n/serverMessage";
import { isUnsizedNumeric } from "../../irTypes";
import { buildTableUpdateInput } from "../../pages/tables/helpers";
import type { ListedTable } from "../../types/admin";
import { keyColumns, tableRef, type KeySizes, type RelForm } from "./relationship-types";

/** A table a relationship joins, by the name it gives the table, and its columns there, separated
 *  by commas. */
export interface KeyEnd {
  table: string;
  columns: string;
}

/** The columns of a relationship's end that are numeric with no size, as their table has them. */
export function unsizedColumns(tables: ListedTable[], end: KeyEnd): string[] {
  const columns = tables.find((t) => tableRef(t) === end.table)?.columns ?? [];
  return [...new Set(keyColumns(end.columns))].filter((name) =>
    columns.some((c) => c.columnName === name && isUnsizedNumeric(c.dataType, c.subtype)),
  );
}

/** Each table a form joins, with its columns there. */
function endsOf(form: RelForm): KeyEnd[] {
  const ends = [{ table: form.sourceTableId, columns: form.sourceColumn }];
  if (form.targetType !== "function") {
    ends.push({ table: form.targetTableId, columns: form.targetColumn });
  }
  if (form.viaTable) {
    ends.push({
      table: form.viaTable,
      columns: `${form.viaSourceColumn},${form.viaTargetColumn}`,
    });
  }
  return ends;
}

/** How many of the columns a form is keyed on still need a size. */
export function missingSizes(form: RelForm, tables: ListedTable[]): number {
  const missing = new Set<string>();
  for (const end of endsOf(form)) {
    for (const column of unsizedColumns(tables, end)) {
      if (!form.keySizes[end.table]?.[column]) missing.add(JSON.stringify([end.table, column]));
    }
  }
  return missing.size;
}

/** The sizes given in a form for the columns it is still keyed on. */
export function givenSizes(form: RelForm, tables: ListedTable[]): KeySizes {
  const given: KeySizes = {};
  for (const end of endsOf(form)) {
    for (const column of unsizedColumns(tables, end)) {
      const type = form.keySizes[end.table]?.[column];
      if (type) given[end.table] = { ...given[end.table], [column]: type };
    }
  }
  return given;
}

/** Saves the sizes given for key columns, each on its table as the table's own form saves it:
 *  what refused one, or null once all are saved. */
export function useSaveKeySizes(): (sizes: KeySizes) => Promise<string | null> {
  const readTables = useReadTableDetails();
  const { updateTable } = useUpdateTable();
  return useCallback(
    async (sizes) => {
      const refs = Object.keys(sizes);
      if (refs.length === 0) return null;
      const tables = await readTables();
      for (const ref of refs) {
        const table = tables.find((t) => tableRef(t) === ref);
        if (!table) throw new Error(`table ${ref} is not registered`);
        const result = await updateTable(
          buildTableUpdateInput({
            ...table,
            columns: table.columns.map((c) =>
              sizes[ref][c.columnName] ? { ...c, dataType: sizes[ref][c.columnName] } : c,
            ),
          }),
        );
        if (!result.success) return serverMessage(result, result.message);
      }
      return null;
    },
    [readTables, updateTable],
  );
}
