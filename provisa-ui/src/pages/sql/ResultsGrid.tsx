// Copyright (c) 2026 Kenneth Stott
// Canary: baf9c61c-5a3f-446c-9f8f-d174a71c0bc4
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// Sortable/filterable/groupable client-side results grid, driven by
// useResultsGrid. Shared by the SQL workbench results tab, the admin Reports
// viewer, and the table preview modal.

import { columnLabel } from "../../lib/columnKeys";
import { useEffect, type ReactNode } from "react";
import { Link } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { ActionIcon, Anchor, Badge, Button, Text, TextInput } from "@mantine/core";
import { Select } from "../../components/Select";
import { ColumnFilterMenu } from "./ColumnFilterMenu";
import { describeFilter } from "./columnFilterLabel";
import { ChevronsLeft, ChevronLeft, ChevronRight, ChevronsRight, FilterX, X } from "lucide-react";
import { COL_MIN, PAGE_SIZES } from "./types";
import { formatCell } from "./formatCell";
import type { ProvenanceEntry } from "./exportXlsx";
import { GridCommands } from "./GridCommands";
import type { ResultsGridState } from "./useResultsGrid";
import { useScreenGrid, type ScreenSample } from "../../mcp/screenState";
import { useDialogParam } from "../../components/modal/useDialogParam";
import {
  TELEMETRY_ID_RE,
  TELEMETRY_PARAM,
  telemetryIdKind,
  telemetryParamValue,
} from "../../components/telemetry/traceDetails";
import { Tip } from "../../components/Tip";
import { HOVER_BAR_HOST } from "../../components/HoverBar";
import { AskPollyButton, INLINE_POLLY_HOST } from "../../components/InlinePolly";
import { useInlinePollyReady } from "../../components/inlinePollyReady";
import { usePolly } from "../../context/pollyState";
import { columnAsk } from "./inlinePollySql";
import { NestedHead, NestedRowOf } from "../../components/nested/NestedRows";
import { flatRows, rowKey } from "../../lib/nestedValues";
import { GroupRow, SortGroupLabel, ariaSort } from "./SortGroupParts";

/** A cell of the grid's own rows: one line, a number to the right. */
const gridCell = (v: unknown) => ({
  className: typeof v === "number" ? "col-num" : undefined,
  style: { overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" } as const,
});

interface ResultsGridProps {
  grid: ResultsGridState;
  /** Unfiltered row count (for the "filtered from N" hint). */
  totalRowCount: number;
  /** Show the per-column multi-level group-by toggles (default true). */
  groupable?: boolean;
  /** REQ-1441: what produced these rows — the relation, its definition, the statement that ran.
      Recorded on the workbook's provenance sheet alongside the reader's own grid choices. */
  provenance?: ProvenanceEntry[];
  /** Base name for the exported workbook, without extension (default "results"). */
  exportName?: string;
  /** REQ-1444: server-paged callers pass a reader for the WHOLE relation under the current
      filter/sort/group choices. Both exports use it instead of the page on screen; without it the
      grid already holds every row and the page is the relation. */
  fetchAllRows?: () => Promise<Record<string, unknown>[]>;
  /** REQ-1937: the rows held are only part of the result (cut at a row limit). A filter then
      applies to the rows loaded, and the grid says so. */
  rowsPartial?: boolean;
  /** REQ-2430: the rows held are the run's sample (its mode and row count); null when not. */
  rowsSample?: ScreenSample | null;
  /** REQ-2123: a row is clicked (the profile runs modal picks a run, or a measure's history). */
  onRowClick?: (row: Record<string, unknown>) => void;
  /** REQ-2123: the row drawn as selected. */
  selectedRow?: (row: Record<string, unknown>) => boolean;
  /** REQ-1386: the page a cell opens, by its column and value; null leaves the cell as text. */
  cellHref?: (column: string, value: unknown) => string | null;
  /** REQ-029: shown where the rows would be when the result was written to the results store
      instead of coming back. The toolbar stays, so the reader can narrow the query and run again. */
  notice?: ReactNode;
  /** REQ-2436: the statement that made these rows; given, each column's header offers Ask Polly. */
  pollyStatement?: string;
}

export function ResultsGrid({
  grid,
  totalRowCount,
  groupable = true,
  provenance = [],
  exportName = "results",
  fetchAllRows,
  rowsPartial = false,
  rowsSample = null,
  onRowClick,
  selectedRow,
  cellHref,
  notice,
  pollyStatement,
}: ResultsGridProps) {
  const { t } = useTranslation();
  const inlineReady = useInlinePollyReady();
  const { askInline } = usePolly();
  const askColumns = inlineReady && pollyStatement !== undefined;
  // REQ-2115: Polly's read_screen reports the grid's columns and row count, never its rows.
  // REQ-2430: and each column's type, whether the rows are a sample, and the sort and grouping in
  // force, so she sets the grid's own controls from where they stand.
  useScreenGrid({
    columns: grid.baseColumns.map(columnLabel),
    types: grid.baseColumns.map((c) => grid.columnKinds[c]),
    rows: totalRowCount,
    partial: rowsPartial,
    sample: rowsSample,
    sort: grid.sorts.map((s) => ({ column: columnLabel(s.col), dir: s.dir })),
    groupBy: grid.groupBy.map(columnLabel),
  });
  // REQ-2432: the reader's first filter on a sample or partial result offers a Polly hint.
  const { setRowsPartial } = grid;
  useEffect(() => {
    setRowsPartial(rowsPartial || rowsSample !== null);
  }, [setRowsPartial, rowsPartial, rowsSample]);
  // Trace/span ids in any column drill down to the full span record.
  // REQ-2277 rule 4: a trace's or span's details open by the URL; the shell draws the dialog.
  const telemetry = useDialogParam(TELEMETRY_PARAM);
  const {
    sorts,
    filters,
    setFilterSpec,
    setFilterText,
    columnKinds,
    activeFilters,
    valuesOf,
    rowsHeld,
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
    handleSort,
    handleResizeStart,
    serverPaged,
    hasMore,
  } = grid;
  const span = displayColumns.length + (lists.size > 0 ? 1 : 0);
  const canGoBack = page > 0;
  const canGoForward = serverPaged ? hasMore : page < totalPages - 1;

  const drawCell = (v: unknown, c: string) => {
    // REQ-1437: an instant reaches the grid in the engine's wire form. formatCell renders it for a
    // reader — no T, no fractional seconds, no zone suffix — and leaves every other value exactly
    // as it arrived.
    const text = formatCell(v);
    if (text === null) return <span className="null-val">{t("sqlResultsPanel.nullValue")}</span>;
    const href = cellHref?.(columnLabel(c), v) ?? null;
    if (href !== null)
      return (
        <Anchor component={Link} to={href} inherit>
          {text}
        </Anchor>
      );
    const kind = telemetryIdKind(c);
    if (kind === null || !TELEMETRY_ID_RE.test(text)) return text;
    return (
      <Tip text={t("traceDetails.openDetails")}>
        <Anchor
          component="button"
          type="button"
          inherit
          onClick={() => telemetry.open(telemetryParamValue(kind, text))}
        >
          {text}
        </Anchor>
      </Tip>
    );
  };

  return (
    // minHeight 0: in a box only capped in height (a list that grows to its rows), the grid shrinks
    // to the cap and its rows scroll.
    <div style={{ display: "flex", flexDirection: "column", height: "100%", minHeight: 0 }}>
      {/* REQ-2430: the grid's controls change only what it shows (an export writes a file for
          the reader), so Polly's presses on them ask no one to confirm (data-changes here, on
          the filter chips, on the header row and on the commands over its corner). */}
      <div
        data-changes="false"
        style={{
          display: "flex",
          alignItems: "center",
          gap: "0.5rem",
          padding: "0.25rem 0.75rem",
          borderBottom: "1px solid var(--border)",
          flexShrink: 0,
          background: "var(--surface)",
          fontSize: "0.72rem",
          color: "var(--text-muted)",
        }}
        data-testid="results-grid-head"
      >
        {/* REQ-1442: always on the toolbar, disabled when there is nothing to clear — the reader
            who filtered several columns to nothing needs one control, not one per column. */}
        <Tip text={t("sqlResultsPanel.clearFiltersTitle")}>
          <Button
            variant="default"
            size="compact-xs"
            onClick={clearFilters}
            disabled={!hasFilters}
            data-testid="clear-filters-btn"
            leftSection={<FilterX size={11} />}
          >
            {t("sqlResultsPanel.clearFilters")}
          </Button>
        </Tip>
        {/* A landed result's rows are in the results store, not here: the notice says how many,
            and a count of the rows on screen would read "0 rows" beside it. */}
        {notice === undefined && (
          <Text component="span" size="xs" c="dimmed">
            {t("sqlResultsPanel.rowCount", { count: displayRows.length })}
            {!serverPaged && displayRows.length < totalRowCount && groupBy.length === 0
              ? t("sqlResultsPanel.filteredFrom", { count: totalRowCount })
              : ""}
          </Text>
        )}
        <div style={{ flex: 1 }} />
        {/* REQ-1438: rows per page is the reader's choice, offered whether or not the current
            result happens to spill past one page. */}
        <Tip text={t("sqlResultsPanel.rowsPerPage")} named>
          <Select
            size="xs"
            w={78}
            aria-label={t("sqlResultsPanel.rowsPerPage")}
            data={PAGE_SIZES.map((n) => String(n))}
            value={String(pageSize)}
            onChange={(v) => {
              if (v !== null) setPageSize(Number(v));
            }}
            allowDeselect={false}
            data-testid="page-size-select"
          />
        </Tip>
        {(totalPages > 1 || serverPaged) && (
          <>
            <ActionIcon
              variant="subtle"
              size="sm"
              aria-label={t("sqlResultsPanel.firstPage")}
              onClick={() => setPage(0)}
              disabled={page === 0}
            >
              <ChevronsLeft size={13} />
            </ActionIcon>
            <ActionIcon
              variant="subtle"
              size="sm"
              aria-label={t("sqlResultsPanel.previousPage")}
              onClick={() => setPage((p) => Math.max(0, p - 1))}
              disabled={!canGoBack}
            >
              <ChevronLeft size={13} />
            </ActionIcon>
            <Text component="span" size="xs">
              {serverPaged
                ? t("sqlResultsPanel.pageNumber", { page: page + 1 })
                : t("sqlResultsPanel.pageIndicator", { page: page + 1, total: totalPages })}
            </Text>
            <ActionIcon
              variant="subtle"
              size="sm"
              aria-label={t("sqlResultsPanel.nextPage")}
              onClick={() => setPage((p) => p + 1)}
              disabled={!canGoForward}
            >
              <ChevronRight size={13} />
            </ActionIcon>
            {!serverPaged && (
              <ActionIcon
                variant="subtle"
                size="sm"
                aria-label={t("sqlResultsPanel.lastPage")}
                onClick={() => setPage(totalPages - 1)}
                disabled={!canGoForward}
              >
                <ChevronsRight size={13} />
              </ActionIcon>
            )}
          </>
        )}
      </div>
      {activeFilters.length > 0 && (
        <div
          style={{
            display: "flex",
            alignItems: "center",
            flexWrap: "wrap",
            gap: "0.35rem",
            padding: "0.25rem 0.75rem",
            borderBottom: "1px solid var(--border)",
            flexShrink: 0,
            fontSize: "0.72rem",
          }}
          data-testid="filter-chips"
          data-changes="false"
        >
          {activeFilters.map((f) => (
            <Badge
              key={f.col}
              size="md"
              variant="light"
              tt="none"
              data-testid={`filter-chip-${f.col}`}
              rightSection={
                <ActionIcon
                  size="xs"
                  variant="transparent"
                  aria-label={t("columnFilter.removeFilter", { column: f.col })}
                  data-testid={`filter-chip-remove-${f.col}`}
                  onClick={() => {
                    setFilterSpec(f.col, null);
                    setFilterText(f.col, "");
                  }}
                >
                  <X size={11} />
                </ActionIcon>
              }
            >
              {describeFilter(t, f)}
            </Badge>
          ))}
          {rowsPartial && (
            <Text component="span" size="xs" c="dimmed" data-testid="filter-partial-note">
              {t("columnFilter.appliesToLoaded", { count: rowsHeld })}
            </Text>
          )}
        </div>
      )}
      {/* REQ-2431: the grid's own commands float over its top-right corner (the one HoverBar), in a
          host that does not scroll, so they stay put while the rows scroll under them. The last
          column's title keeps their width free (App.css), so its own controls stay clear. */}
      <div
        className={`${HOVER_BAR_HOST} results-grid-host`}
        style={{ flex: 1, minHeight: 0, display: "flex", flexDirection: "column" }}
      >
        <GridCommands
          columns={displayColumns}
          rows={displayRows}
          readAll={fetchAllRows}
          flat={
            lists.size > 0
              ? () => flatRows({ columns: displayColumns, rows: displayRows, lists })
              : undefined
          }
          exportName={exportName}
          provenance={provenance}
          scope={
            serverPaged && !fetchAllRows
              ? t("sqlResultsPanel.provScopePage", { page: page + 1, pageSize })
              : t("sqlResultsPanel.provScopeAll")
          }
          filters={activeFilters.map((f) => describeFilter(t, f)).join("\n")}
          sorts={sorts}
          groupBy={groupBy}
        />
        <div style={{ flex: 1, overflow: "auto" }}>
          {notice ?? (
            <table
              className="data-table sql-results-table"
              style={{
                fontSize: "0.78rem",
                tableLayout: "fixed",
                width: "max-content",
                minWidth: "100%",
              }}
            >
              <thead data-changes="false">
                <tr>
                  <NestedHead lists={lists} />
                  {displayColumns.map((c) => {
                    const isGroupable = groupable && baseColumns.includes(c);
                    return (
                      <th
                        key={c}
                        className={sorts.some((s) => s.col === c) ? "col-sorted" : undefined}
                        aria-sort={ariaSort(sorts, c)}
                        style={{
                          width: colWidths[c] ?? autoWidths[c] ?? 140,
                          minWidth: COL_MIN,
                        }}
                        {...(askColumns ? { [INLINE_POLLY_HOST]: "" } : {})}
                      >
                        <SortGroupLabel
                          col={c}
                          sorts={sorts}
                          onSort={handleSort}
                          groupBy={groupBy}
                          onGroup={isGroupable ? toggleGroupBy : undefined}
                        />
                        {baseColumns.includes(c) && (
                          <div style={{ display: "flex", alignItems: "stretch", gap: 0 }}>
                            <Tip text={t("columnFilter.syntaxHint")}>
                              <TextInput
                                style={{ flex: 1 }}
                                size="xs"
                                variant="unstyled"
                                className="th-filter"
                                aria-label={`${t("sqlResultsPanel.filterPlaceholder")} ${columnLabel(c)}`}
                                data-testid={`results-filter-${c}`}
                                value={filters[c] ?? ""}
                                onChange={(e) => {
                                  // Read before the updater: React runs a functional updater on a later
                                  // render pass, when the synthetic event has been pooled and
                                  // currentTarget is null — typing a filter threw there.
                                  const next = e.currentTarget.value;
                                  setFilterText(c, next);
                                }}
                                onClick={(e) => e.stopPropagation()}
                                placeholder={t("sqlResultsPanel.filterPlaceholder")}
                              />
                            </Tip>
                            <ColumnFilterMenu
                              col={c}
                              kind={columnKinds[c] ?? "text"}
                              current={activeFilters.find((f) => f.col === c)?.spec ?? null}
                              values={valuesOf(c)}
                              valuesFromPage={rowsPartial || serverPaged}
                              rowsHeld={rowsHeld}
                              onApply={(spec) => setFilterSpec(c, spec)}
                            />
                            {askColumns && (
                              <AskPollyButton
                                inHeader
                                testId={`results-ask-polly-${c}`}
                                onAsk={(anchor) =>
                                  askInline(
                                    columnAsk(
                                      anchor,
                                      columnLabel(c),
                                      columnKinds[c],
                                      pollyStatement,
                                      t,
                                    ),
                                  )
                                }
                              />
                            )}
                          </div>
                        )}
                        <div
                          role="separator"
                          aria-label={t("sqlResultsPanel.resizeColumn")}
                          onMouseDown={(e) => handleResizeStart(c, e)}
                          style={{
                            position: "absolute",
                            insetInlineEnd: 0,
                            top: 0,
                            bottom: 0,
                            width: "5px",
                            cursor: "col-resize",
                          }}
                        />
                      </th>
                    );
                  })}
                </tr>
              </thead>
              <tbody>
                {/* REQ-1436: an empty page says so inside the table, under the live header row, so the
                filter that emptied it stays on screen and can be cleared. */}
                {pagedItems.length === 0 && (
                  <tr data-testid="results-grid-empty">
                    <td
                      colSpan={span}
                      style={{ padding: "1.5rem", textAlign: "center", color: "var(--text-dim)" }}
                    >
                      <Text size="sm" c="dimmed">
                        {t("tablePreview.noRows")}
                      </Text>
                    </td>
                  </tr>
                )}
                {pagedItems.map((item, i) =>
                  item.type === "group" ? (
                    <GroupRow
                      key={item.key}
                      group={item}
                      span={span}
                      collapsed={collapsedGroups.has(item.key)}
                      onToggle={toggleGroupCollapsed}
                    />
                  ) : (
                    <NestedRowOf
                      key={lists.size > 0 ? rowKey(item.row) : i}
                      row={item.row}
                      columns={displayColumns}
                      lists={lists}
                      draw={drawCell}
                      rowProps={{
                        className:
                          [
                            onRowClick ? "clickable" : "",
                            selectedRow?.(item.row) ? "row-selected" : "",
                          ]
                            .filter(Boolean)
                            .join(" ") || undefined,
                        "aria-selected": selectedRow ? selectedRow(item.row) : undefined,
                        onClick: onRowClick ? () => onRowClick(item.row) : undefined,
                        style: onRowClick ? { cursor: "pointer" } : undefined,
                      }}
                      cellProps={gridCell}
                    />
                  ),
                )}
              </tbody>
            </table>
          )}
        </div>
      </div>
    </div>
  );
}
