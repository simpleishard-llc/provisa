// Copyright (c) 2026 Kenneth Stott
// Canary: 6dc34bb2-3544-4d1d-8435-aacf03c335aa
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// What a graph's Include options leave out, as the conditions of the query it opens as.

import type { Where } from "../../api/metaGraph";
import type { QueryScope } from "./graphModel";
import { PASSES_THROUGH } from "./tableViews";

/** Every one of ``conds``; none when there are none. */
export const all = (conds: Where[]): Where | undefined =>
  conds.length === 0 ? undefined : conds.length === 1 ? conds[0] : { _and: conds };

/** REQ-2136, REQ-2174 (amended 2026-12-05, PARAMETERIZED TABLES IN GRAPHS, and 2026-12-17, VIEWS IN
 * GRAPHS): a graph's two Include options, as the query it opens as states them. The graph reads
 * every table and leaves out what an option off hides, to say how many (graphModel's
 * withoutParameterized and withoutViews); the query it opens as answers what it draws. ``centres``:
 * the nodes the graph is centred on, each kept whatever the options. */
export interface Included {
  parameterized: boolean;
  views: boolean;
  centres: readonly string[];
}

/** Every table and view: what a graph reads. */
export const EVERY_TABLE: Included = { parameterized: true, views: true, centres: [] };

/** The meta views' property telling a table with a parameter, on a table. */
export const PARAMETERIZED = "parameterized";

/** The tables (their ids) and columns (their keys) ``centres`` names: a column's table with it. */
export function centredOn(centres: readonly string[]): { tables: number[]; columns: string[] } {
  const columns = centres.filter((c) => c.startsWith("c:")).map((c) => c.slice(2));
  const tables = [
    ...centres.filter((c) => c.startsWith("t:")).map((c) => Number(c.slice(2))),
    // A column's key is its table's id and its name (table_columns.column_key).
    ...columns.map((k) => Number(k.slice(0, k.indexOf(":")))),
  ];
  return { tables: [...new Set(tables)].sort((a, b) => a - b), columns: [...columns].sort() };
}

/** What the ontology's query reads: a view's scope, and -- for the query it opens as -- the Include
 * options it draws by. Absent: every table, as the view reads. */
export type Asked = QueryScope & { include?: Included };

/** A table the Include options draw, as conditions on it. */
export function tableDrawn({ include = EVERY_TABLE }: Pick<Asked, "include">): Where[] {
  const { tables } = centredOn(include.centres);
  const drawn = (flag: string): Where =>
    tables.length === 0
      ? { [flag]: { eq: false } }
      : { _or: [{ [flag]: { eq: false } }, { id: { in: tables } }] };
  return [
    ...(include.parameterized ? [] : [drawn(PARAMETERIZED)]),
    ...(include.views ? [] : [drawn(PASSES_THROUGH)]),
  ];
}

/** A column the Include options draw, as conditions on it: a view's that computes its value. */
export function columnDrawn({ include = EVERY_TABLE }: Pick<Asked, "include">): Where[] {
  if (include.views) return [];
  const { tables, columns } = centredOn(include.centres);
  const computed: Where = { [PASSES_THROUGH]: { eq: false } };
  if (tables.length === 0) return [computed];
  return [{ _or: [computed, { table_id: { in: tables } }, { column_key: { in: columns } }] }];
}

/** ``conds`` as the where of a relationship; none when there are none. */
export const narrowed = (conds: Where[]): { where?: Where } => {
  const where = all(conds);
  return where === undefined ? {} : { where };
};
