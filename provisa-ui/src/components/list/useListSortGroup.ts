// Copyright (c) 2026 Kenneth Stott
// Canary: 4c8e1f27-9a3d-4b60-8e15-2d7f6a0c93b8
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { useCallback, useMemo, useState } from "react";

/**
 * REQ-1940: sort and group are standard on every list, taken from the Register Tables page.
 * A page declares its columns; the hook owns the state and produces the ordered, grouped items.
 *
 * Sort cycles ascending, descending, off. Group is multi-level (click order sets the level);
 * groups are ordered by key and a group header collapses its rows.
 */
export interface ListColumn<T> {
  key: string;
  /** Column header text; also names the column in a group header ("Source: acme"). */
  label: string;
  /** Present when the column sorts. */
  sortValue?: (row: T) => string | number;
  /** Present when the column groups (categorical columns). */
  groupValue?: (row: T) => string;
}

export type ListItem<T> =
  | { type: "header"; level: number; key: string; label: string; count: number }
  | { type: "row"; row: T };

export interface ListSortGroup<T> {
  columns: ListColumn<T>[];
  testPrefix: string;
  sortCol: string | null;
  sortDir: "asc" | "desc";
  toggleSort: (key: string) => void;
  groupBy: string[];
  toggleGroup: (key: string) => void;
  collapsed: Set<string>;
  toggleCollapsed: (key: string) => void;
  /** Sorted, then grouped; collapsed groups contribute only their header. */
  items: ListItem<T>[];
  /** REQ-2367: zero-based page, clamped to the pages that exist. */
  page: number;
  setPage: (page: number) => void;
  pageCount: number;
  /** The one page of `items` the list draws (`ListItems` draws this unless handed other items). */
  paged: ListItem<T>[];
}

/** REQ-2367: the one page size of every list. */
export const LIST_PAGE_SIZE = 50;

/** REQ-2367: how many pages `count` items make. */
export function pageCountOf(count: number, size: number): number {
  return Math.max(1, Math.ceil(count / size));
}

/**
 * The items one page shows. Paging runs over the whole sorted, grouped item list, so filter, sort
 * and group have already acted on every row. A page that opens inside a group is led by that
 * group's headers, so the rows are never shown without the group they belong to.
 */
export function pageItems<T>(state: ListSortGroup<T>, page: number, size: number): ListItem<T>[] {
  const slice = state.items.slice(page * size, (page + 1) * size);
  if (page === 0 || slice.length === 0 || slice[0].type === "header") return slice;
  const lead: ListItem<T>[] = [];
  let level = Infinity;
  for (let i = page * size - 1; i >= 0 && level > 1; i--) {
    const item = state.items[i];
    if (item.type === "header" && item.level < level) {
      lead.unshift(item);
      level = item.level;
    }
  }
  return [...lead, ...slice];
}

export function useListSortGroup<T>(
  rows: T[],
  columns: ListColumn<T>[],
  testPrefix: string,
  /** A page that opens already sorted (the user can still cycle it off). */
  initialSortCol: string | null = null,
  /** A page that opens already grouped (the user can still ungroup it). */
  initialGroupBy: string[] = [],
): ListSortGroup<T> {
  const [sortCol, setSortCol] = useState<string | null>(initialSortCol);
  const [sortDir, setSortDir] = useState<"asc" | "desc">("asc");
  const [groupBy, setGroupBy] = useState<string[]>(initialGroupBy);
  const [collapsed, setCollapsed] = useState<Set<string>>(new Set());
  const [page, setPage] = useState(0);

  const toggleSort = useCallback(
    (key: string) => {
      setPage(0);
      if (sortCol !== key) {
        setSortCol(key);
        setSortDir("asc");
      } else if (sortDir === "asc") {
        setSortDir("desc");
      } else {
        setSortCol(null);
        setSortDir("asc");
      }
    },
    [sortCol, sortDir],
  );

  const toggleGroup = useCallback((key: string) => {
    setPage(0);
    setGroupBy((prev) => (prev.includes(key) ? prev.filter((g) => g !== key) : [...prev, key]));
    // A different grouping has different group keys: collapsed state from the old one is stale.
    setCollapsed(new Set());
  }, []);

  const toggleCollapsed = useCallback(
    (key: string) =>
      setCollapsed((prev) => {
        const next = new Set(prev);
        if (next.has(key)) next.delete(key);
        else next.add(key);
        return next;
      }),
    [],
  );

  const items = useMemo(() => {
    const byKey = new Map(columns.map((c) => [c.key, c]));
    let ordered = rows;
    if (sortCol) {
      const sortValue = byKey.get(sortCol)?.sortValue;
      if (!sortValue) throw new Error(`list column "${sortCol}" is not sortable`);
      ordered = [...rows].sort((a, b) => {
        const av = sortValue(a);
        const bv = sortValue(b);
        const cmp =
          typeof av === "number" && typeof bv === "number"
            ? av - bv
            : String(av).localeCompare(String(bv));
        return sortDir === "asc" ? cmp : -cmp;
      });
    }
    if (groupBy.length === 0) {
      return ordered.map((row): ListItem<T> => ({ type: "row", row }));
    }
    const out: ListItem<T>[] = [];
    const emit = (subset: T[], level: number, parentKey: string) => {
      const col = byKey.get(groupBy[level]);
      const groupValue = col?.groupValue;
      if (!col || !groupValue) throw new Error(`list column "${groupBy[level]}" is not groupable`);
      const buckets = new Map<string, T[]>();
      for (const row of subset) {
        const k = groupValue(row);
        const bucket = buckets.get(k);
        if (bucket) bucket.push(row);
        else buckets.set(k, [row]);
      }
      const keys = [...buckets.keys()].sort((a, b) => a.localeCompare(b));
      for (const k of keys) {
        const members = buckets.get(k)!;
        const compositeKey = parentKey ? `${parentKey}|${k}` : k;
        out.push({
          type: "header",
          level: level + 1,
          key: compositeKey,
          label: `${col.label}: ${k}`,
          count: members.length,
        });
        if (collapsed.has(compositeKey)) continue;
        if (level + 1 < groupBy.length) emit(members, level + 1, compositeKey);
        else for (const row of members) out.push({ type: "row", row });
      }
    };
    emit(ordered, 0, "");
    return out;
  }, [rows, columns, sortCol, sortDir, groupBy, collapsed]);

  const pageCount = pageCountOf(items.length, LIST_PAGE_SIZE);
  const safePage = Math.min(page, pageCount - 1);
  const state: ListSortGroup<T> = {
    columns,
    testPrefix,
    sortCol,
    sortDir,
    toggleSort,
    groupBy,
    toggleGroup,
    collapsed,
    toggleCollapsed,
    items,
    page: safePage,
    setPage,
    pageCount,
    paged: [],
  };
  state.paged = pageItems(state, safePage, LIST_PAGE_SIZE);
  return state;
}

/** The columns of a list that neither sorts nor groups (`useListPage`). */
const NO_COLUMNS: ListColumn<unknown>[] = [];

/**
 * A row the list is to bring into view: the page holding ``index`` opens once per new ``key`` (a
 * link's column, one refused Save), so the reader may then page away. An ``index`` of -1 (the row
 * is not listed yet) waits.
 */
export interface OpenRow {
  key: unknown;
  index: number;
}

export interface ListPage<T> {
  state: ListSortGroup<T>;
  /** The one page of rows. */
  rows: T[];
  /** The place in the whole list of the page's first row: ``rows[i]`` is row ``first + i``. */
  first: number;
  /** Opens the page holding the row at ``index`` of the whole list (one just added to it). */
  showRow: (index: number) => void;
}

/**
 * REQ-2367: a list that is not a sorted table -- a book of terms, a file tree, a preview's rows, the
 * tables or columns inside a detail panel or an edit form -- pages its rows through the same shared
 * paging. Draw `rows` (the one page), then `<ListPager state={state} />` under them. ``of`` names
 * what the list is of: another one opens on its first page.
 */
export function useListPage<T>(
  rows: T[],
  testPrefix: string,
  { of, open }: { of?: string | number; open?: OpenRow | null } = {},
): ListPage<T> {
  const state = useListSortGroup(rows, NO_COLUMNS as ListColumn<T>[], testPrefix);
  const { setPage } = state;
  const showRow = useCallback(
    (index: number) => setPage(Math.floor(index / LIST_PAGE_SIZE)),
    [setPage],
  );
  const [shownOf, setShownOf] = useState(of);
  const [opened, setOpened] = useState<unknown>(null);
  const wanted = open?.key ?? null;
  if (shownOf !== of) {
    setShownOf(of);
    setOpened(null);
    setPage(0);
  } else if (wanted !== opened && (wanted === null || (open && open.index >= 0))) {
    setOpened(wanted);
    if (open && wanted !== null) showRow(open.index);
  }
  return {
    state,
    rows: state.paged.flatMap((item) => (item.type === "row" ? [item.row] : [])),
    first: state.page * LIST_PAGE_SIZE,
    showRow,
  };
}
