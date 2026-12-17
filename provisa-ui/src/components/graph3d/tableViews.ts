// Copyright (c) 2026 SimpleIsHard LLC
// Canary: 35d33e0f-73d0-4127-9060-1d49d9dac9f4
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2174 (amended 2026-12-17, VIEWS IN GRAPHS): whether a table read is a view (a __derived__
// table), and whether it or a column of it passes base columns through unchanged -- the meta
// views' passes_through, which the server reads off the model's column lineage; the UI never
// reads a view's SQL for it.

import { relationName } from "../../naming";
import { DERIVED_SOURCE_ID } from "../../types/admin";

/** The column the server marks a pass-through by, on a table and on a column. */
export const PASSES_THROUGH = "passes_through";

/** A table's fields that say whether it is a view, and one that passes through. */
export const VIEW_FIELDS = ["source_id", PASSES_THROUGH];

/** A table as VIEW_FIELDS reads it. */
export interface ViewFacts {
  sourceId?: string | null;
  passesThrough?: boolean | null;
}

/** ``row``'s table, named ``name``, marked a view, and a pass-through where it is one; nothing for
 * a table that is no view, or whose source was not read. */
export function viewOf(
  row: ViewFacts | null | undefined,
  name: { domainId: string; tableName: string },
): { view?: string; passesThrough?: true } {
  if (row?.sourceId !== DERIVED_SOURCE_ID) return {};
  return {
    view: relationName(name),
    ...(row.passesThrough === true ? { passesThrough: true } : {}),
  };
}

/** A column as PASSES_THROUGH reads it: null on a column of a table that is no view. */
export interface PassesThrough {
  passesThrough?: boolean | null;
}

/** A view's column marked a pass-through where the server says it is one. */
export const columnPassesThrough = (
  c: PassesThrough | null | undefined,
): { passesThrough?: true } => (c?.passesThrough === true ? { passesThrough: true } : {});
