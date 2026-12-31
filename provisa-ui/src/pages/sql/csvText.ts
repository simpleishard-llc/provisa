// Copyright (c) 2026 Kenneth Stott
// Canary: 9a283824-d1d1-4254-86a6-cb229f47340c
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// Rows as CSV: what a result's Download CSV writes, and the GraphQL results table's copy.

import { columnLabel } from "../../lib/columnKeys";
import { written, type GridRow } from "./sortGroup";

function csvCell(v: unknown): string {
  const s = v == null ? "" : written(v);
  return s.includes(",") || s.includes('"') || s.includes("\n") ? `"${s.replace(/"/g, '""')}"` : s;
}

export function csvText(columns: readonly string[], rows: readonly GridRow[]): string {
  return [
    columns.map((c) => csvCell(columnLabel(c))),
    ...rows.map((row) => columns.map((c) => csvCell(row[c]))),
  ]
    .map((line) => line.join(","))
    .join("\n");
}
