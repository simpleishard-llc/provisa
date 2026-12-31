// Copyright (c) 2026 Kenneth Stott
// Canary: 26186c98-13f3-45ce-b219-3be52a202997
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import type { Relationship } from "../../types/admin";
import type { RelForm } from "./relationship-types";

/** What a relationship joins, end to end: the parts JoinLine writes. */
export interface JoinEnds {
  sourceTable: string;
  sourceColumn: string;
  /** The junction it goes through; null for a direct join. */
  through: string | null;
  /** The target table and its columns, or the function and its argument. */
  target: { table: string; column: string } | { fn: string; arg: string };
}

export function joinOf(r: Relationship): JoinEnds {
  return {
    sourceTable: r.sourceTableName,
    sourceColumn: r.sourceColumn,
    through: r.shape === "direct" ? null : (r.viaTableName ?? ""),
    target: r.targetFunctionName
      ? { fn: r.targetFunctionName, arg: r.functionArg ?? "" }
      : { table: r.targetTableName ?? "", column: r.targetColumn ?? "" },
  };
}

export function joinOfForm(form: RelForm): JoinEnds {
  const toTable = form.targetType === "table";
  return {
    sourceTable: form.sourceTableId,
    sourceColumn: form.sourceColumn,
    through: toTable && form.viaTable ? form.viaTable : null,
    target: toTable
      ? { table: form.targetTableId, column: form.targetColumn }
      : { fn: form.targetFunctionName, arg: form.functionArg },
  };
}
