// Copyright (c) 2026 Kenneth Stott
// Canary: bdb02abe-af39-4a87-9c6f-4d14b4de4c8a
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2174 (amended 2026-12-05, PARAMETERIZED TABLES IN GRAPHS): a table's parameters by key --
// REQ-1986's mark, a column with a native filter -- read with the table, so the graph can leave a
// parameterized table out. The meta view states a parameter's limits on its parameter columns
// alone (parameter_opaque is null on every other column, _meta_views.py). A product's member is
// never parameterized (data_product.py refuses it), so only the tables reached through a term or a
// relationship read them.

import { rowsOf, type Selection } from "../../api/metaGraph";

export const PARAMETERS: NonNullable<Selection["rels"]> = {
  parameters: {
    to: "table_columns",
    sel: { fields: ["column_key"] },
    where: { parameter_opaque: { is_null: false } },
  },
};

/** A table's parameters as PARAMETERS reads them. */
export interface Parameters {
  parameters?: { columnKey: string }[] | null;
}

/** ``row``'s table marked parameterized when it has a parameter; nothing when it has none, or
 * they were not read. */
export function parameterized(row: Parameters | null | undefined): { parameterized?: true } {
  const rows = row ? rowsOf(row.parameters) : undefined;
  return rows !== undefined && rows.length > 0 ? { parameterized: true } : {};
}
