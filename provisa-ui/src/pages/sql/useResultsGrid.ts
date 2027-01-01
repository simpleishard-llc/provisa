// Copyright (c) 2026 Kenneth Stott
// Canary: 666732ad-0b71-47d2-844c-22474f9b2199
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// Client-side results-grid state shared by the SQL workbench, the admin Reports
// viewer, and the table preview modal: filter -> group -> sort -> page, plus
// column widths, clipboard copy, and column profiling. File exports live in
// ResultsGrid — REQ-1444 reads past the page, which this hook cannot do.

import { columnLabel } from "../../lib/columnKeys";
import { nestedTable, orderValue } from "../../lib/nestedValues";
import React, { useState, useCallback, useEffect, useMemo, useRef } from "react";
import { CHAR_PX, COL_MAX, COL_MIN, PAGE_SIZE } from "./types";
import type { ColumnProfile } from "./types";
import {
  distinctValues,
  effectiveSpec,
  isUsable,
  matchesFilter,
  kindFromType,
  kindFromValues,
  type ActiveFilter,
  type ColumnKind,
  type FilterSpec,
} from "./columnFilter";
import { getStoredJson, setStored } from "../../lib/browserStorage";
import {
  groupedItems,
  nextSorts,
  sortedRows,
  toggledIn,
  toggledKey,
  written,
  type GridItem,
  type GridSort,
} from "./sortGroup";
import { ReshapeCounter, type ReshapeAct } from "../../context/pollyHints";

export interface ResultsGridState {
  sorts: GridSort[];
  filters: Record<string, string>;
  setFilters: React.Dispatch<React.SetStateAction<Record<string, string>>>;
  /** REQ-1937: filters chosen from a column's filter menu, one per column. A column carries either
      one of these or the quick syntax typed in its box, never both. */
  filterSpecs: Record<string, FilterSpec>;
  /** Set (or with null, drop) a column's menu filter; it replaces whatever was typed in the box. */
  setFilterSpec: (col: string, spec: FilterSpec | null) => void;
  /** Type into a column's filter box; it replaces the column's menu filter. */
  setFilterText: (col: string, text: string) => void;
  /** Each column's filter kind: its declared type, else read off the values held. */
  columnKinds: Record<string, ColumnKind>;
  /** The filters in force, usable ones only: what the rows are narrowed by and the chips show. */
  activeFilters: ActiveFilter[];
  /** Distinct values of a column in the rows the grid holds, with counts. */
  valuesOf: (col: string) => { value: string; count: number }[];
  /** How many rows the grid holds before any filter. */
  rowsHeld: number;
  /** REQ-1442: true when at least one column filter is narrowing the result. */
  hasFilters: boolean;
  /** REQ-1442: drop every column filter at once and return to the first page. */
  clearFilters: () => void;
  /** Ordered multi-level grouping columns; empty = ungrouped. */
  groupBy: string[];
  toggleGroupBy: (col: string) => void;
  collapsedGroups: Set<string>;
  toggleGroupCollapsed: (key: string) => void;
  /** Columns eligible for the header group-by toggle (the raw result columns). */
  baseColumns: string[];
  page: number;
  setPage: React.Dispatch<React.SetStateAction<number>>;
  /** REQ-1438: rows per page, chosen by the reader and retained with the other grid choices. */
  pageSize: number;
  setPageSize: (n: number) => void;
  displayColumns: string[];
  /** REQ-2427: the columns that hold a list in some row; its row opens it as a subtable. */
  lists: ReadonlySet<string>;
  displayRows: Record<string, unknown>[];
  pagedItems: GridItem[];
  totalPages: number;
  colWidths: Record<string, number>;
  autoWidths: Record<string, number>;
  profile: ColumnProfile[];
  handleSort: (col: string) => void;
  handleResizeStart: (col: string, e: React.MouseEvent) => void;
  handleDownloadProfile: () => void;
  resetGrid: () => void;
  /** Server-paged mode: rows are ONE page fetched upstream; the hook does no
      client filter/sort/slice, and the pager advances on hasMore. */
  serverPaged: boolean;
  hasMore: boolean;
  /** REQ-2432: the grid drawing the rows says whether they are a sample or partial, for the Polly
      hint the reader's first filter on such a result offers. */
  setRowsPartial: (partial: boolean) => void;
}

interface PersistedGridChoices {
  sorts?: GridSort[];
  /** REQ-1937: the one stored shape of column filters. An older `filters` value is not read. */
  columnFilters?: { text: Record<string, string>; specs: Record<string, FilterSpec> };
  groupBy?: string[];
  colWidths?: Record<string, number>;
  pageSize?: number;
}

const NO_LISTS: ReadonlySet<string> = new Set();

function loadChoices(storageKey: string | undefined): PersistedGridChoices {
  if (!storageKey) return {};
  return getStoredJson<PersistedGridChoices>(`provisa.grid.${storageKey}`) ?? {};
}

export function useResultsGrid(
  givenRows: Record<string, unknown>[],
  resultColumns: string[],
  /** When set, filter/group/sort choices and column widths persist to localStorage under this key
      and restore on the next mount (per-report / per-table retention). */
  storageKey?: string,
  /** Present = server-paged: the caller fetches one page at a time (pushing
      filters/sorts/grouping into the query) and reports whether more exist. */
  server?: { hasMore: boolean },
  /** REQ-1937: each column's declared type, when the caller knows it. A column without one is typed
      from its values. */
  columnTypes?: Record<string, string | null | undefined>,
  /** REQ-2427: draw a nested record's fields as columns and its lists as subtables. For rows held
      whole only: a server-paged grid's columns are those its statement can name. */
  nested = false,
): ResultsGridState {
  const [sorts, setSorts] = useState<GridSort[]>(() => loadChoices(storageKey).sorts ?? []);
  const [filters, setFilters] = useState<Record<string, string>>(
    () => loadChoices(storageKey).columnFilters?.text ?? {},
  );
  const [filterSpecs, setFilterSpecs] = useState<Record<string, FilterSpec>>(
    () => loadChoices(storageKey).columnFilters?.specs ?? {},
  );
  const [colWidths, setColWidths] = useState<Record<string, number>>(
    () => loadChoices(storageKey).colWidths ?? {},
  );
  const [groupBy, setGroupBy] = useState<string[]>(() => loadChoices(storageKey).groupBy ?? []);
  const [collapsedGroups, setCollapsedGroups] = useState<Set<string>>(new Set());
  const [page, setPage] = useState(0);
  // REQ-1438: retained per report/table exactly like the other choices — a reader who works a
  // report at 500 rows a page should not reset it to 100 on every visit.
  const [pageSize, setPageSizeState] = useState<number>(
    () => loadChoices(storageKey).pageSize ?? PAGE_SIZE,
  );
  const resizingRef = useRef<{ col: string; startX: number; startW: number } | null>(null);

  useEffect(() => {
    if (!storageKey) return;
    setStored(
      `provisa.grid.${storageKey}`,
      JSON.stringify({
        sorts,
        columnFilters: { text: filters, specs: filterSpecs },
        groupBy,
        colWidths,
        pageSize,
      }),
    );
  }, [storageKey, sorts, filters, filterSpecs, groupBy, colWidths, pageSize]);

  const {
    columns: baseColumns,
    rows: resultRows,
    lists,
  } = useMemo(() => {
    const columns = resultColumns.length > 0 ? resultColumns : Object.keys(givenRows[0] ?? {});
    return nested ? nestedTable(columns, givenRows) : { columns, rows: givenRows, lists: NO_LISTS };
  }, [givenRows, resultColumns, nested]);
  // What a row is filtered, sorted, grouped and profiled by in a column: a list by its items' number.
  const valueOf = useCallback(
    (row: Record<string, unknown>, col: string) =>
      lists.has(col) ? orderValue(row, col) : row[col],
    [lists],
  );

  // REQ-2432: the reader's own filters and sorts on ONE result count toward a Polly hint. A result
  // is known by its columns, its row count and its first and last rows: callers rebuild the rows
  // array on each render (the profile tables), so its identity is not the result's. A server-paged
  // grid refetches its rows on every filter and sort, so there it is the table the grid shows.
  const isServerPaged = server != null;
  const resultKey = useMemo(() => {
    if (isServerPaged) return storageKey ?? baseColumns.join("\u0000");
    const rowText = (row: Record<string, unknown> | undefined) =>
      row ? baseColumns.map((c) => written(row[c])).join("\u0001") : "";
    return [
      baseColumns.join("\u0000"),
      resultRows.length,
      rowText(resultRows[0]),
      rowText(resultRows[resultRows.length - 1]),
    ].join("\u0002");
  }, [isServerPaged, storageKey, baseColumns, resultRows]);
  const resultKeyRef = useRef(resultKey);
  const rowsPartialRef = useRef(false);
  const sortsRef = useRef(sorts);
  const counterRef = useRef<{ key: string; counter: ReshapeCounter } | null>(null);
  useEffect(() => {
    resultKeyRef.current = resultKey;
    sortsRef.current = sorts;
  });
  const setRowsPartial = useCallback((partial: boolean) => {
    rowsPartialRef.current = partial;
  }, []);
  const readerActed = useCallback((act: ReshapeAct) => {
    const key = resultKeyRef.current;
    let held = counterRef.current;
    if (held === null || held.key !== key) {
      held = { key, counter: new ReshapeCounter() };
      counterRef.current = held;
    }
    held.counter.act(act, rowsPartialRef.current);
  }, []);

  // Grouping never changes the column set — group values become collapsible
  // row headers within the table, not aggregates.
  const displayColumns = baseColumns;

  // REQ-1937: a column's filter family comes from the type the server reports for it, through the
  // one table in columnFilter.ts. A column the result reports no type for is typed from the
  // values the grid holds.
  const columnKinds = useMemo(() => {
    const out: Record<string, ColumnKind> = {};
    for (const c of baseColumns) {
      const declared = columnTypes?.[c];
      out[c] = lists.has(c)
        ? "number"
        : declared
          ? kindFromType(declared)
          : kindFromValues(resultRows.map((r) => r[c]));
    }
    return out;
  }, [baseColumns, columnTypes, resultRows, lists]);

  const activeFilters = useMemo(() => {
    const out: ActiveFilter[] = [];
    for (const col of baseColumns) {
      const kind = columnKinds[col];
      const spec = effectiveSpec(kind, filterSpecs[col], filters[col]);
      if (spec && isUsable(kind, spec)) out.push({ col, kind, spec });
    }
    return out;
  }, [baseColumns, columnKinds, filterSpecs, filters]);

  const serverPaged = server != null;
  const serverHasMore = server?.hasMore ?? false;

  const displayRows = useMemo(() => {
    let rows = [...resultRows];
    if (serverPaged) return rows; // filtering/sorting already happened in the query
    for (const { col, kind, spec } of activeFilters) {
      rows = rows.filter((r) => matchesFilter(kind, spec, valueOf(r, col)));
    }
    return sorts.length > 0 ? sortedRows(rows, sorts, valueOf) : rows;
  }, [resultRows, activeFilters, sorts, serverPaged, valueOf]);

  const items = useMemo(
    () => groupedItems(displayRows, groupBy, collapsedGroups, valueOf),
    [displayRows, groupBy, collapsedGroups, valueOf],
  );

  const autoWidths = useMemo(() => {
    const widths: Record<string, number> = {};
    for (const col of displayColumns) {
      const headerLen = columnLabel(col).length;
      const maxDataLen = displayRows.slice(0, 50).reduce((m, r) => {
        const v = valueOf(r, col);
        return Math.max(m, v == null ? 4 : written(v).length);
      }, 0);
      widths[col] = Math.min(
        COL_MAX,
        Math.max(COL_MIN, Math.max(headerLen, maxDataLen) * CHAR_PX + 24),
      );
    }
    return widths;
  }, [displayRows, displayColumns, valueOf]);

  const pagedItems = useMemo(
    () => (serverPaged ? items : items.slice(page * pageSize, (page + 1) * pageSize)),
    [items, page, pageSize, serverPaged],
  );

  // Server mode never knows the total; the pager runs on hasMore instead.
  const totalPages = serverPaged
    ? page + 1 + (serverHasMore ? 1 : 0)
    : Math.max(1, Math.ceil(items.length / pageSize));

  // A resize renumbers every page, so the reader goes back to the first one rather than to a
  // page number that now points somewhere else in the relation.
  const setPageSize = useCallback((n: number) => {
    setPageSizeState(n);
    setPage(0);
  }, []);

  // REQ-1442: clearing filters one input at a time is the only way back from a filter that emptied
  // the grid, and a reader who narrowed six columns has to find all six. This drops them together.
  const hasFilters = useMemo(
    () => Object.values(filters).some((f) => f !== "") || Object.keys(filterSpecs).length > 0,
    [filters, filterSpecs],
  );

  const clearFilters = useCallback(() => {
    setFilters({});
    setFilterSpecs({});
    setPage(0);
  }, []);

  const setFilterSpec = useCallback(
    (col: string, spec: FilterSpec | null) => {
      if (spec) readerActed({ kind: "filter", column: col });
      setFilterSpecs((prev) => {
        const next = { ...prev };
        if (spec) next[col] = spec;
        else delete next[col];
        return next;
      });
      setFilters((prev) => {
        if (!(col in prev)) return prev;
        const next = { ...prev };
        delete next[col];
        return next;
      });
      setPage(0);
    },
    [readerActed],
  );

  const setFilterText = useCallback(
    (col: string, text: string) => {
      if (text !== "") readerActed({ kind: "filter", column: col });
      setFilters((prev) => ({ ...prev, [col]: text }));
      setFilterSpecs((prev) => {
        if (!(col in prev)) return prev;
        const next = { ...prev };
        delete next[col];
        return next;
      });
      setPage(0);
    },
    [readerActed],
  );

  const valuesOf = useCallback(
    (col: string) => distinctValues(resultRows, col, valueOf),
    [resultRows, valueOf],
  );

  const toggleGroupBy = useCallback((col: string) => {
    setGroupBy((prev) => toggledIn(prev, col));
    setCollapsedGroups(new Set());
    setPage(0);
  }, []);

  const toggleGroupCollapsed = useCallback((key: string) => {
    setCollapsedGroups((prev) => toggledKey(prev, key));
    setPage(0);
  }, []);

  const handleSort = useCallback(
    (col: string) => {
      // The click that takes a column's sort away (after descending) sets nothing.
      const current = sortsRef.current.find((s) => s.col === col);
      if (current?.dir !== "desc") readerActed({ kind: "sort", column: col });
      setPage(0);
      setSorts((prev) => nextSorts(prev, col));
    },
    [readerActed],
  );

  const handleResizeStart = useCallback((col: string, e: React.MouseEvent) => {
    e.preventDefault();
    e.stopPropagation();
    const th = (e.currentTarget as HTMLElement).closest("th") as HTMLElement;
    const startW = th.offsetWidth;
    resizingRef.current = { col, startX: e.clientX, startW };
    const onMove = (ev: MouseEvent) => {
      if (!resizingRef.current) return;
      const delta = ev.clientX - resizingRef.current.startX;
      const newW = Math.max(60, resizingRef.current.startW + delta);
      setColWidths((prev) => ({ ...prev, [resizingRef.current!.col]: newW }));
    };
    const onUp = () => {
      resizingRef.current = null;
      document.removeEventListener("mousemove", onMove);
      document.removeEventListener("mouseup", onUp);
    };
    document.addEventListener("mousemove", onMove);
    document.addEventListener("mouseup", onUp);
  }, []);

  const profile = useMemo((): ColumnProfile[] => {
    if (resultRows.length === 0) return [];
    return baseColumns.map((col) => {
      const vals = resultRows.map((r) => valueOf(r, col));
      const nullCount = vals.filter((v) => v === null || v === undefined).length;
      const blankCount = vals.filter((v) => typeof v === "string" && v.trim() === "").length;
      const nonNull = vals.filter((v) => v !== null && v !== undefined);
      const freq: Map<string, number> = new Map();
      for (const v of vals) {
        const k = v === null || v === undefined ? "NULL" : written(v);
        freq.set(k, (freq.get(k) ?? 0) + 1);
      }
      const distinctCount = freq.size;
      const constantValue = distinctCount === 1 ? vals[0] : undefined;
      const numbers = nonNull.filter((v) => typeof v === "number") as number[];
      const mean = numbers.length > 0 ? numbers.reduce((a, b) => a + b, 0) / numbers.length : null;
      const sorted = [...nonNull].sort((a, b) => (a! < b! ? -1 : a! > b! ? 1 : 0));
      const min = sorted.length > 0 ? (sorted[0] as string | number) : null;
      const max = sorted.length > 0 ? (sorted[sorted.length - 1] as string | number) : null;
      const topValues = [...freq.entries()]
        .sort((a, b) => b[1] - a[1])
        .slice(0, 5)
        .map(([value, count]) => ({ value, count }));
      return {
        col,
        nullCount,
        blankCount,
        distinctCount,
        constantValue,
        min,
        max,
        mean,
        topValues,
      };
    });
  }, [resultRows, baseColumns, valueOf]);

  const handleDownloadProfile = useCallback(() => {
    const named = profile.map((p) => ({ ...p, col: columnLabel(p.col) }));
    const blob = new Blob([JSON.stringify(named, null, 2)], { type: "application/json" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = "profile.json";
    a.click();
    URL.revokeObjectURL(url);
  }, [profile]);

  const resetGrid = useCallback(() => {
    setSorts([]);
    setFilters({});
    setFilterSpecs({});
    setColWidths({});
    setGroupBy([]);
    setCollapsedGroups(new Set());
    setPage(0);
    setPageSizeState(PAGE_SIZE);
  }, []);

  return {
    sorts,
    filters,
    setFilters,
    filterSpecs,
    setFilterSpec,
    setFilterText,
    columnKinds,
    activeFilters,
    valuesOf,
    rowsHeld: resultRows.length,
    hasFilters,
    clearFilters,
    groupBy,
    toggleGroupBy,
    collapsedGroups,
    toggleGroupCollapsed,
    baseColumns,
    page,
    setPage,
    pageSize,
    setPageSize,
    displayColumns,
    lists,
    displayRows,
    pagedItems,
    totalPages,
    colWidths,
    autoWidths,
    profile,
    handleSort,
    handleResizeStart,
    handleDownloadProfile,
    resetGrid,
    serverPaged,
    hasMore: serverHasMore,
    setRowsPartial,
  };
}
