// Copyright (c) 2026 Kenneth Stott
// Canary: c541ebda-d703-4ebf-8a5a-b07a6929e25f
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { useQuery } from "@apollo/client/react";
import { useDebouncedValue } from "@mantine/hooks";
import type { CopiedTag, RegisteredTable } from "../types/admin";
import { CopiedTags } from "./admin.graphql";

/** What of a table's form tells which tags its save copies. */
const asked = (t: RegisteredTable) => ({
  sourceId: t.sourceId,
  domainId: t.domainId,
  schemaName: t.schemaName,
  tableName: t.tableName,
  alias: t.alias || null,
  columns: t.columns.map((c) => ({ name: c.columnName, alias: c.alias || null, visibleTo: [] })),
  computedColumns: t.computedColumns.map((c) => ({ name: c.name, expression: c.expression })),
  // A definition the caller is not shown is left out: the server reads the stored one.
  ...(t.viewSql
    ? { viewSql: t.viewSql }
    : t.viewMetrics
      ? {
          viewMetrics: {
            metrics: t.viewMetrics.metrics,
            dimensions: t.viewMetrics.dimensions,
            filters: t.viewMetrics.filters,
          },
        }
      : {}),
});

/** REQ-1375: the tags saving `table` copies to its derived columns, as the server tells them; none
 *  for a table with no derived column, and while `off`. */
export function useCopiedTags(table: RegisteredTable, off: boolean) {
  const derived =
    table.viewSql != null || table.viewMetrics != null || table.computedColumns.length > 0;
  const [input] = useDebouncedValue(JSON.stringify(asked(table)), 300);
  const skip = off || !derived || !table.domainId;
  const { data, previousData, error } = useQuery<{ copiedTags: CopiedTag[] }>(CopiedTags, {
    variables: { input: JSON.parse(input) },
    skip,
    fetchPolicy: "network-only",
  });
  return {
    tags: skip ? [] : ((data ?? previousData)?.copiedTags ?? []),
    problem: skip || error === undefined ? null : error.message,
  };
}
