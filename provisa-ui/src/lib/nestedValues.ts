// Copyright (c) 2026 Kenneth Stott
// Canary: 7862e1f2-7789-41dd-bf54-e76dc5ecf84c
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// Nested values as a table (REQ-2427): a record's fields are columns named by their path
// (pet.name), and a list stays one value, drawn as a subtable of its own (components/nested) or
// written to a file as one row per item. JSON that arrives as text is read as what it holds.

import { columnLabel, keyAt } from "./columnKeys";

export type NestedRow = Record<string, unknown>;

export interface NestedTable {
  columns: string[];
  rows: NestedRow[];
  /** The columns that hold a list in some row. */
  lists: ReadonlySet<string>;
}

const isRecord = (v: unknown): v is NestedRow =>
  typeof v === "object" && v !== null && !Array.isArray(v);

/** `value` with every JSON text in it read. */
function read(value: unknown): unknown {
  if (typeof value === "string") {
    if (!/^(\{[\s\S]*\}|\[[\s\S]*\])$/.test(value)) return value;
    let held: unknown;
    try {
      held = JSON.parse(value);
    } catch {
      return value; // text that only begins and ends as JSON does
    }
    return read(held);
  }
  if (Array.isArray(value)) return value.map(read);
  if (isRecord(value))
    return Object.fromEntries(Object.entries(value).map(([k, v]) => [k, read(v)]));
  return value;
}

/** The columns `values` make at `path`: a record's fields in its place, and the path itself where a
 *  value is no record. A record without fields is no value. */
function columnsAt(path: string, values: unknown[]): string[] {
  const records = values.filter(isRecord);
  const keys = [...new Set(records.flatMap(Object.keys))];
  const own = values.some((v) => v !== null && v !== undefined && !isRecord(v));
  return [
    ...(own || keys.length === 0 ? [path] : []),
    ...keys.flatMap((k) =>
      columnsAt(
        `${path}.${k}`,
        records.map((r) => r[k]),
      ),
    ),
  ];
}

function put(row: NestedRow, path: string, value: unknown): void {
  if (!isRecord(value)) row[path] = value;
  else for (const [k, v] of Object.entries(value)) put(row, `${path}.${k}`, v);
}

function tableOf(columns: string[], rows: NestedRow[]): NestedTable {
  const lists = new Set(columns.filter((c) => rows.some((r) => Array.isArray(r[c]))));
  return { columns, rows, lists };
}

/** `rows` with their nested records as columns, each in its column's place. A nested column whose
 *  paths a column of the result is named as (contact beside "contact.email") is keyed by its
 *  position too, so that each keeps its own values. */
export function nestedTable(columns: readonly string[], rows: readonly NestedRow[]): NestedTable {
  const held = rows.map((r) => columns.map((c) => read(r[c])));
  const keys = columns.map((c, i) =>
    columns.some((other) => other.startsWith(`${c}.`)) &&
    held.some((values) => isRecord(values[i]) || Array.isArray(values[i]))
      ? keyAt(c, i)
      : c,
  );
  return tableOf(
    [
      ...new Set(
        keys.flatMap((key, i) =>
          columnsAt(
            key,
            held.map((values) => values[i]),
          ),
        ),
      ),
    ],
    held.map((values) => {
      const row: NestedRow = {};
      keys.forEach((key, i) => put(row, key, values[i]));
      return row;
    }),
  );
}

/** The items of the lists in column `path`, its columns named by their whole path: `path` itself
 *  for an item that is no record. */
export function listTable(path: string, items: readonly unknown[]): NestedTable {
  return nestedTable(
    [path],
    items.map((item) => ({ [path]: item })),
  );
}

/** A column of the list at `path` as its subtable names it. */
export const labelIn = (path: string, column: string): string =>
  columnLabel(
    column === path ? path.slice(path.lastIndexOf(".") + 1) : column.slice(path.length + 1),
  );

/** What a row sorts and groups by in a column: a list by its number of items. */
export function orderValue(row: NestedRow, column: string): unknown {
  const cell = row[column];
  return Array.isArray(cell) ? cell.length : cell;
}

const keys = new WeakMap<NestedRow, number>();
let keyed = 0;
/** A row's own key, the same wherever it is sorted to: an open row stays open there, and the rows
 *  of another answer are closed. */
export function rowKey(row: NestedRow): number {
  const held = keys.get(row);
  if (held !== undefined) return held;
  keys.set(row, ++keyed);
  return keyed;
}

/** A cell of a list column as its items: a lone value beside lists is one. */
const itemsOf = (cell: unknown): unknown[] =>
  Array.isArray(cell) ? cell : cell === null || cell === undefined ? [] : [cell];

/** How many rows `flatRows` would make of `table`. */
export function flatRowCount(table: NestedTable): number {
  return perRowCounts(table).reduce((sum, n) => sum + n, 0);
}

function perRowCounts({ rows, lists }: NestedTable): number[] {
  const counts = rows.map(() => 1);
  for (const c of lists) {
    const items = rows.map((r) => itemsOf(r[c]));
    const inner = perRowCounts(listTable(c, items.flat()));
    let at = 0;
    items.forEach((of, i) => {
      const made = inner.slice(at, (at += of.length)).reduce((sum, n) => sum + n, 0);
      counts[i] *= Math.max(1, made);
    });
  }
  return counts;
}

/** `table` without lists, as a file holds it: one row per item of a list, the rest of the row
 *  repeated on each. Several lists in a row make every combination of their items; a row whose
 *  lists are empty is still a row. */
export function flatRows(table: NestedTable): { columns: string[]; rows: NestedRow[] } {
  const { columns, perRow } = flatPerRow(table);
  return { columns, rows: perRow.flat() };
}

function flatPerRow({ columns, rows, lists }: NestedTable): {
  columns: string[];
  perRow: NestedRow[][];
} {
  let perRow: NestedRow[][] = rows.map((r) => [
    Object.fromEntries(columns.filter((c) => !lists.has(c)).map((c) => [c, r[c]])),
  ]);
  const made = columns.flatMap((c) => {
    if (!lists.has(c)) return [c];
    const items = rows.map((r) => itemsOf(r[c]));
    const inner = flatPerRow(listTable(c, items.flat()));
    let at = 0;
    perRow = perRow.map((held, i) => {
      const parts = inner.perRow.slice(at, (at += items[i].length)).flat();
      return parts.length === 0 ? held : held.flatMap((h) => parts.map((p) => ({ ...h, ...p })));
    });
    return inner.columns;
  });
  return { columns: [...new Set(made)], perRow };
}
