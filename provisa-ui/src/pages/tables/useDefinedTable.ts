// Copyright (c) 2026 Kenneth Stott
// Canary: 9f3b6d18-47a2-4c5e-b0d9-2e8c71f5a634
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2234: the state of a table defined in Register tables: what it reads, the name and schema it
// is registered under, the columns it has, and its entry in its source's mapping.

import { useState } from "react";
import { defineSourceTable } from "../../api/admin";
import { useSuggestColumnAliases } from "../../hooks/useNameSuggestions";
import {
  definedSchemaName,
  definedTableInput,
  definedTableName,
  namesItsTable,
  NEW_DEFINITION,
  registeredAs,
  requiredDefinition,
  rowColumns,
  type TableDefinition,
} from "./definedTables";
import { previewedColumns } from "./queryTables";
import type { ColumnForm } from "./types";

/** The table being defined on a source, or null while another kind of table is chosen. */
export function useDefinedTable({
  defining,
  sourceId,
  sourceType,
  database,
  typedName,
  roleIds,
}: {
  defining: boolean;
  sourceId: string;
  sourceType: string;
  database: string;
  /** The name given to a table its source does not name itself. */
  typedName: string;
  roleIds: string[];
}) {
  const suggestColumnAliases = useSuggestColumnAliases();
  // What is typed is of one source: another source's starts empty.
  const [held, setHeld] = useState({ sourceId, definition: NEW_DEFINITION });
  const [saving, setSaving] = useState(false);
  if (!defining) return null;
  const definition = held.sourceId === sourceId ? held.definition : NEW_DEFINITION;
  const named = namesItsTable(sourceType);
  const tableName = definedTableName(sourceType, definition, sourceId, typedName);
  const written = (columns: ColumnForm[]) => columns.filter((c) => c.name.trim() !== "");

  return {
    named,
    tableName,
    schemaName: definedSchemaName(sourceType, definition, database),
    definition,
    setDefinition: (next: TableDefinition) => setHeld({ sourceId, definition: next }),
    /** The fields it cannot be registered without, with their values. */
    required: {
      ...(named ? { tableName } : {}),
      ...requiredDefinition(sourceType, definition),
    },
    saving,
    /** Every column it is registered with: those of each row, then those defined. */
    columnsOf: async (columns: ColumnForm[]): Promise<ColumnForm[]> => [
      ...(await previewedColumns(
        rowColumns(sourceType, definition),
        roleIds,
        suggestColumnAliases,
      )),
      ...registeredAs(sourceType, written(columns)),
    ],
    /** The source's mapping says how a table it does not list is read: it is saved there before the
     * table goes on to be registered. */
    save: async (columns: ColumnForm[]): Promise<void> => {
      if (!named) return;
      setSaving(true);
      try {
        await defineSourceTable(
          sourceId,
          definedTableInput(
            sourceType,
            definition,
            tableName,
            written(columns).filter((c) => c.selected),
          ),
        );
      } finally {
        setSaving(false);
      }
    },
  };
}
