// Copyright (c) 2026 Kenneth Stott
// Canary: 6235dd3e-ce96-454b-8905-ce4200277cac
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// How a result's rows sort and group in the reader's browser: the SQL results grid
// (useResultsGrid) and an answer's table (pages/nl/ResultTable, REQ-2427) are ordered by this one.

export type GridRow = Record<string, unknown>;

/** The columns sorted by, the first of them first. */
export interface GridSort {
  col: string;
  dir: "asc" | "desc";
}

/** A group header row (collapsible) or a data row, in render order. */
export type GridItem =
  | { type: "group"; level: number; col: string; value: string; count: number; key: string }
  | { type: "row"; row: GridRow };

/** An exact decimal arrives as text ("5.60"), so a number is read from either form. */
const DECIMAL = /^-?\d+(\.\d+)?([eE][+-]?\d+)?$/;
export const isNumber = (v: unknown) =>
  typeof v === "number" ? Number.isFinite(v) : typeof v === "string" && DECIMAL.test(v);

/** A value as text: a nested record or list by what it holds. */
export const written = (v: unknown): string =>
  typeof v === "object" ? JSON.stringify(v) : String(v);

/** What a row sorts and groups by in a column. */
type ValueOf = (row: GridRow, col: string) => unknown;
const cellOf: ValueOf = (row, col) => row[col];

/** `rows` in the order of `sorts`; a column whose every value is a number sorts as numbers. */
export function sortedRows(
  rows: readonly GridRow[],
  sorts: readonly GridSort[],
  valueOf: ValueOf = cellOf,
): GridRow[] {
  const keys = sorts.map(({ col, dir }) => ({
    col,
    sign: dir === "asc" ? 1 : -1,
    numbers: rows.every((r) => {
      const v = valueOf(r, col);
      return v == null || isNumber(v);
    }),
  }));
  return [...rows].sort((a, b) => {
    for (const { col, sign, numbers } of keys) {
      const av = valueOf(a, col);
      const bv = valueOf(b, col);
      if (av == null && bv == null) continue;
      const cmp =
        av == null
          ? 1
          : bv == null
            ? -1
            : numbers
              ? Number(av) - Number(bv)
              : written(av).localeCompare(written(bv));
      if (cmp !== 0) return cmp * sign;
    }
    return 0;
  });
}

/** The sorts after a click on `col`: ascending, then descending, then none. */
export function nextSorts(sorts: GridSort[], col: string): GridSort[] {
  const held = sorts.find((s) => s.col === col);
  if (held === undefined) return [...sorts, { col, dir: "asc" }];
  if (held.dir === "asc") return sorts.map((s) => (s === held ? { col, dir: "desc" } : s));
  return sorts.filter((s) => s !== held);
}

/** `list` with `item` put last, or taken out where it is held. */
export const toggledIn = (list: string[], item: string): string[] =>
  list.includes(item) ? list.filter((i) => i !== item) : [...list, item];

export function toggledKey(keys: ReadonlySet<string>, key: string): Set<string> {
  const next = new Set(keys);
  if (!next.delete(key)) next.add(key);
  return next;
}

/** The group tree of `rows` in render order: a header item per group value at each level, its rows
 *  (or sub-groups) beneath it, what is under a collapsed header left out. */
export function groupedItems(
  rows: readonly GridRow[],
  groupBy: readonly string[],
  collapsed: ReadonlySet<string>,
  valueOf: ValueOf = cellOf,
): GridItem[] {
  const build = (held: readonly GridRow[], level: number, prefix: string): GridItem[] => {
    if (level === groupBy.length) return held.map((row) => ({ type: "row", row }));
    const col = groupBy[level];
    const buckets = new Map<string, GridRow[]>();
    for (const r of held) {
      const v = valueOf(r, col);
      const value = v == null ? "null" : written(v);
      const bucket = buckets.get(value);
      if (bucket) bucket.push(r);
      else buckets.set(value, [r]);
    }
    const out: GridItem[] = [];
    for (const [value, bucketRows] of buckets) {
      const key = `${prefix}\u0000${value}`;
      out.push({ type: "group", level, col, value, count: bucketRows.length, key });
      if (!collapsed.has(key)) out.push(...build(bucketRows, level + 1, key));
    }
    return out;
  };
  return build(rows, 0, "");
}
