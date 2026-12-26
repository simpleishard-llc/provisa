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
import { useState, type ReactNode } from "react";
import { Link } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { ActionIcon, Anchor, Badge, Button, Text, TextInput } from "@mantine/core";
import { Select } from "../../components/Select";
import { ColumnFilterMenu } from "./ColumnFilterMenu";
import { describeFilter } from "./columnFilterLabel";
import { notifications } from "@mantine/notifications";
import {
  Copy,
  Check,
  ChevronDown,
  ChevronsLeft,
  ChevronLeft,
  ChevronRight,
  ChevronsRight,
  FilterX,
  Layers,
  X,
} from "lucide-react";
import { COL_MIN, PAGE_SIZES } from "./types";
import { formatCell } from "./formatCell";
import { downloadXlsx, type ProvenanceEntry, type XlsxLabels } from "./exportXlsx";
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
import { AskPollyButton, INLINE_POLLY_HOST } from "../../components/InlinePolly";
import { useInlinePollyReady } from "../../components/inlinePollyReady";
import { usePolly } from "../../context/pollyState";
import { columnAsk } from "./inlinePollySql";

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
  // Trace/span ids in any column drill down to the full span record.
  // REQ-2277 rule 4: a trace's or span's details open by the URL; the shell draws the dialog.
  const telemetry = useDialogParam(TELEMETRY_PARAM);
  const [exporting, setExporting] = useState(false);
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
    displayRows,
    pagedItems,
    totalPages,
    colWidths,
    autoWidths,
    copiedResults,
    handleSort,
    handleResizeStart,
    handleCopyResults,
    serverPaged,
    hasMore,
  } = grid;
  const canGoBack = page > 0;
  const canGoForward = serverPaged ? hasMore : page < totalPages - 1;

  // REQ-1441: the caller's facts describe the relation; these describe this export of it.
  // REQ-1444: the export is the whole relation under the current choices, not the page on screen —
  // a server-paged caller reads the remaining pages first, so the scope line says "all rows" and
  // only a caller that cannot read past its page (there is none today) would say otherwise.
  const handleDownloadXlsx = () => runExport(writeXlsx);
  const handleDownloadCsv = () => runExport(writeCsv);

  // REQ-1444: both exports take the same rows — the whole relation when the caller can read past
  // its page, the grid's own rows when it already holds everything.
  const runExport = async (write: (rows: Record<string, unknown>[]) => void | Promise<void>) => {
    setExporting(true);
    try {
      await write(fetchAllRows ? await fetchAllRows() : displayRows);
    } catch (e) {
      notifications.show({ color: "red", message: e instanceof Error ? e.message : String(e) });
    } finally {
      setExporting(false);
    }
  };

  const writeCsv = (rows: Record<string, unknown>[]) => {
    const escape = (v: unknown) => {
      const s = v == null ? "" : String(v);
      return s.includes(",") || s.includes('"') || s.includes("\n")
        ? `"${s.replace(/"/g, '""')}"`
        : s;
    };
    const lines = [displayColumns.map((c) => escape(columnLabel(c))).join(",")];
    for (const row of rows) lines.push(displayColumns.map((c) => escape(row[c])).join(","));
    const url = URL.createObjectURL(new Blob([lines.join("\n")], { type: "text/csv" }));
    const a = document.createElement("a");
    a.href = url;
    a.download = `${exportName}.csv`;
    a.click();
    URL.revokeObjectURL(url);
  };

  const writeXlsx = async (rows: Record<string, unknown>[]) => {
    const none = t("sqlResultsPanel.provNone");
    const entries: ProvenanceEntry[] = [
      ...provenance,
      { label: t("sqlResultsPanel.provExportedAt"), value: new Date().toISOString() },
      {
        label: t("sqlResultsPanel.provScope"),
        value:
          serverPaged && !fetchAllRows
            ? t("sqlResultsPanel.provScopePage", { page: page + 1, pageSize })
            : t("sqlResultsPanel.provScopeAll"),
      },
      { label: t("sqlResultsPanel.provRowsExported"), value: String(rows.length) },
      {
        label: t("sqlResultsPanel.provFilters"),
        value: activeFilters.map((f) => describeFilter(t, f)).join("\n") || none,
      },
      {
        label: t("sqlResultsPanel.provSort"),
        value: sorts.map((s) => `${columnLabel(s.col)} ${s.dir}`).join(", ") || none,
      },
      {
        label: t("sqlResultsPanel.provGroupBy"),
        value: groupBy.map(columnLabel).join(", ") || none,
      },
    ];
    const labels: XlsxLabels = {
      dataSheet: t("sqlResultsPanel.sheetData"),
      provenanceSheet: t("sqlResultsPanel.sheetProvenance"),
      fact: t("sqlResultsPanel.provFact"),
      detail: t("sqlResultsPanel.provDetail"),
      column: t("sqlResultsPanel.colColumn"),
      writtenAs: t("sqlResultsPanel.provWrittenAs"),
      columnsHeading: t("sqlResultsPanel.provColumnsHeading"),
      typeNumber: t("sqlResultsPanel.provTypeNumber"),
      typeDate: t("sqlResultsPanel.provTypeDate"),
      typeText: t("sqlResultsPanel.provTypeText"),
    };
    await downloadXlsx(`${exportName}.xlsx`, displayColumns, rows, entries, labels);
  };

  return (
    // minHeight 0: in a box only capped in height (a list that grows to its rows), the grid shrinks
    // to the cap and its rows scroll.
    <div style={{ display: "flex", flexDirection: "column", height: "100%", minHeight: 0 }}>
      {/* REQ-2430: the grid's controls change only what it shows (an export writes a file for
          the reader), so Polly's presses on them ask no one to confirm (data-changes here, on
          the filter chips and on the header row). */}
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
      >
        <Button
          variant="default"
          size="compact-xs"
          onClick={() => void handleDownloadCsv()}
          loading={exporting}
          data-testid="download-csv-btn"
        >
          {t("sqlResultsPanel.downloadCsv")}
        </Button>
        <Tip text={t("sqlResultsPanel.downloadXlsxTitle")}>
          <Button
            variant="default"
            size="compact-xs"
            onClick={() => void handleDownloadXlsx()}
            loading={exporting}
            data-testid="download-xlsx-btn"
          >
            {t("sqlResultsPanel.downloadXlsx")}
          </Button>
        </Tip>
        <Tip text={t("sqlResultsPanel.copyResultsTitle")}>
          <Button
            variant="default"
            size="compact-xs"
            onClick={handleCopyResults}
            data-testid="copy-results-btn"
            leftSection={
              copiedResults ? (
                <Check size={11} style={{ color: "var(--approve)" }} />
              ) : (
                <Copy size={11} />
              )
            }
          >
            {copiedResults ? t("sqlResultsPanel.copied") : t("sqlResultsPanel.copy")}
          </Button>
        </Tip>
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
                {displayColumns.map((c) => {
                  const sortIdx = sorts.findIndex((s) => s.col === c);
                  const sortEntry = sortIdx !== -1 ? sorts[sortIdx] : null;
                  const isGroupable = groupable && baseColumns.includes(c);
                  const groupLevel = groupBy.indexOf(c);
                  const isGrouped = groupLevel !== -1;
                  return (
                    <th
                      key={c}
                      className={sortEntry ? "col-sorted" : undefined}
                      aria-sort={
                        sortEntry
                          ? sortEntry.dir === "asc"
                            ? "ascending"
                            : "descending"
                          : undefined
                      }
                      style={{
                        width: colWidths[c] ?? autoWidths[c] ?? 140,
                        minWidth: COL_MIN,
                      }}
                      {...(askColumns ? { [INLINE_POLLY_HOST]: "" } : {})}
                    >
                      <div className="th-label" onClick={() => handleSort(c)}>
                        {/* REQ-2430: the column's name is the sort control a reader and Polly reach
                            by name and test id; its click sorts through the row's own, and Enter
                            and Space sort as a click does. */}
                        <span
                          role="button"
                          tabIndex={0}
                          aria-label={t("sqlResultsPanel.sortByCol", { label: columnLabel(c) })}
                          data-testid={`results-sort-${c}`}
                          onKeyDown={(e) => {
                            if (e.key === "Enter" || e.key === " ") {
                              e.preventDefault();
                              handleSort(c);
                            }
                          }}
                          style={{
                            overflow: "hidden",
                            textOverflow: "ellipsis",
                            flex: 1,
                          }}
                        >
                          {columnLabel(c)}
                        </span>
                        {isGroupable && (
                          <Tip
                            text={
                              isGrouped
                                ? t("sqlResultsPanel.ungroupLevel", { level: groupLevel + 1 })
                                : t("sqlResultsPanel.groupByCol", { label: columnLabel(c) })
                            }
                            named
                          >
                            <ActionIcon
                              component="span"
                              variant="transparent"
                              size="xs"
                              data-testid={`results-group-${c}`}
                              aria-label={
                                isGrouped
                                  ? t("sqlResultsPanel.ungroupLevel", { level: groupLevel + 1 })
                                  : t("sqlResultsPanel.groupByCol", { label: columnLabel(c) })
                              }
                              onClick={(e) => {
                                e.stopPropagation();
                                toggleGroupBy(c);
                              }}
                              style={{ opacity: isGrouped ? 1 : 0.35, flexShrink: 0 }}
                            >
                              <Layers
                                size={11}
                                color={isGrouped ? "var(--primary, #6366f1)" : undefined}
                                aria-hidden="true"
                              />
                            </ActionIcon>
                          </Tip>
                        )}
                        {isGroupable && isGrouped && (
                          <Text span fz="0.65rem" c="var(--primary, #6366f1)">
                            {groupLevel + 1}
                          </Text>
                        )}
                        {sortEntry ? (
                          <span
                            style={{
                              display: "flex",
                              alignItems: "center",
                              gap: "0.1rem",
                              flexShrink: 0,
                              fontSize: "0.62rem",
                              color: "var(--primary)",
                            }}
                          >
                            {sorts.length > 1 && (
                              <span style={{ opacity: 0.7 }}>{sortIdx + 1}</span>
                            )}
                            <span>{sortEntry.dir === "asc" ? "▲" : "▼"}</span>
                          </span>
                        ) : (
                          <span
                            style={{
                              fontSize: "0.6rem",
                              color: "var(--text-muted)",
                              opacity: 0.3,
                            }}
                          >
                            ⇅
                          </span>
                        )}
                      </div>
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
                    colSpan={displayColumns.length}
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
                  <tr
                    key={item.key}
                    className="clickable"
                    data-testid={`group-row-${item.col}-${item.value}`}
                    onClick={() => toggleGroupCollapsed(item.key)}
                    style={{ background: "var(--surface)", cursor: "pointer" }}
                  >
                    <td colSpan={displayColumns.length} style={{ fontWeight: 600 }}>
                      <span
                        style={{
                          display: "inline-flex",
                          alignItems: "center",
                          gap: "0.3rem",
                          paddingInlineStart: `${item.level * 16}px`,
                        }}
                      >
                        {collapsedGroups.has(item.key) ? (
                          <ChevronRight size={12} aria-hidden="true" />
                        ) : (
                          <ChevronDown size={12} aria-hidden="true" />
                        )}
                        <span style={{ color: "var(--text-muted)", fontWeight: 400 }}>
                          {columnLabel(item.col)}:
                        </span>
                        {item.value}
                        <span style={{ color: "var(--text-muted)", fontWeight: 400 }}>
                          ({item.count})
                        </span>
                      </span>
                    </td>
                  </tr>
                ) : (
                  <tr
                    key={i}
                    className={
                      [onRowClick ? "clickable" : "", selectedRow?.(item.row) ? "row-selected" : ""]
                        .filter(Boolean)
                        .join(" ") || undefined
                    }
                    aria-selected={selectedRow ? selectedRow(item.row) : undefined}
                    onClick={onRowClick ? () => onRowClick(item.row) : undefined}
                    style={onRowClick ? { cursor: "pointer" } : undefined}
                  >
                    {displayColumns.map((c) => {
                      const v = item.row[c];
                      const isNum = typeof v === "number";
                      // REQ-1437: an instant reaches the grid in the engine's wire form. formatCell
                      // renders it for a reader — no T, no fractional seconds, no zone suffix — and
                      // leaves every other value exactly as it arrived.
                      const text = formatCell(v);
                      const kind = telemetryIdKind(c);
                      const href = text === null ? null : (cellHref?.(columnLabel(c), v) ?? null);
                      return (
                        <td
                          key={c}
                          className={isNum ? "col-num" : undefined}
                          style={{
                            overflow: "hidden",
                            textOverflow: "ellipsis",
                            whiteSpace: "nowrap",
                          }}
                        >
                          {text === null ? (
                            <span className="null-val">{t("sqlResultsPanel.nullValue")}</span>
                          ) : href !== null ? (
                            <Anchor component={Link} to={href} inherit>
                              {text}
                            </Anchor>
                          ) : kind !== null && TELEMETRY_ID_RE.test(text) ? (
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
                          ) : (
                            text
                          )}
                        </td>
                      );
                    })}
                  </tr>
                ),
              )}
            </tbody>
          </table>
        )}
      </div>
    </div>
  );
}
