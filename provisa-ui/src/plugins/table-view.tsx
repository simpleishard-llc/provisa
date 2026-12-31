// Copyright (c) 2026 Kenneth Stott
// Canary: 449553eb-096c-40e9-bb1e-4ccdf6e987bf
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

/**
 * GraphiQL Response Table View
 *
 * Overlays the response panel with a sortable table.
 * Supports multiple root fields with tabs.
 * Toggled via a button in the response toolbar area.
 */

import { useState, useMemo, useCallback, useEffect, useRef } from "react";
import { keepResponse, restoreResponse } from "./graphqlResponseStore";
import { createPortal } from "react-dom";
import { useEditorContext } from "@graphiql/react";
import { parse, print, visit, Kind } from "graphql";
import { lastQueryTiming, type QueryTiming } from "../query-timing";
import { InlineRunTimings } from "../components/QueryTimings";
import { setCurrentQueryStats, subscribeQueryStats, type QueryStats } from "../query-stats";
import { useAuth } from "../context/AuthContext";
import { MermaidDiagram } from "../components/MermaidDiagram";
import { CopySymbolButton } from "../components/CopyButton";
import { HOVER_BAR_HOST, HoverBar } from "../components/HoverBar";
import { Tip } from "../components/Tip";
import { NestedHead, NestedRowOf } from "../components/nested/NestedRows";
import {
  flatRowCount,
  flatRows,
  nestedTable,
  orderValue,
  rowKey,
  type NestedTable,
} from "../lib/nestedValues";
import { csvText } from "../pages/sql/csvText";

type ViewMode = "json" | "table" | "stats";

const PAGE_SIZE = 50;

function injectLimitOffset(query: string, limit: number, offset: number): string {
  const doc = parse(query);
  const patched = visit(doc, {
    OperationDefinition(node) {
      const patchedSelections = node.selectionSet.selections.map((sel) => {
        if (sel.kind !== Kind.FIELD) return sel;
        const filteredArgs = (sel.arguments ?? []).filter(
          (a) => a.name.value !== "limit" && a.name.value !== "offset",
        );
        return {
          ...sel,
          arguments: [
            ...filteredArgs,
            {
              kind: Kind.ARGUMENT,
              name: { kind: Kind.NAME, value: "limit" },
              value: { kind: Kind.INT, value: String(limit) },
            },
            {
              kind: Kind.ARGUMENT,
              name: { kind: Kind.NAME, value: "offset" },
              value: { kind: Kind.INT, value: String(offset) },
            },
          ],
        };
      });
      return { ...node, selectionSet: { ...node.selectionSet, selections: patchedSelections } };
    },
  });
  return print(patched);
}

interface ParsedTable extends NestedTable {
  key: string;
}

function parseResponse(text: string): ParsedTable[] {
  try {
    const parsed = JSON.parse(text);
    if (!parsed?.data) return [];
    const data = parsed.data as Record<string, unknown>;
    const rootKeys = Object.keys(data).filter((k) => !k.startsWith("__"));
    if (rootKeys.length === 0) return [];

    const tables: ParsedTable[] = [];
    for (const rootKey of rootKeys) {
      const rootVal = data[rootKey];
      if (rootVal === null) continue; // redirected field
      const items = Array.isArray(rootVal) ? rootVal : rootVal ? [rootVal] : [];
      if (items.length === 0) {
        tables.push({ key: rootKey, ...nestedTable([], []) });
        continue;
      }

      // A field that answers a plain value (a count) is a column of its own name.
      const rows = items.map((item) =>
        typeof item === "object" && item !== null
          ? (item as Record<string, unknown>)
          : { [rootKey]: item },
      );
      const columns = [...new Set(rows.flatMap((r) => Object.keys(r)))];
      tables.push({ key: rootKey, ...nestedTable(columns, rows) });
    }
    return tables;
  } catch {
    return [];
  }
}

export function ResponseTableOverlay() {
  const [viewMode, setViewMode] = useState<ViewMode>("json");
  const [queryStats, setQueryStats] = useState<QueryStats | null>(null);
  const [activeTab, setActiveTab] = useState(0);
  const [sortCol, setSortCol] = useState<string | null>(null);
  const [sortDir, setSortDir] = useState<"asc" | "desc">("asc");
  const [responseText, setResponseText] = useState("");
  const [copiedJson, setCopiedJson] = useState(false);
  const [copiedCsv, setCopiedCsv] = useState(false);
  const [expandedStatRows, setExpandedStatRows] = useState<Set<number>>(new Set());
  const [timing, setTiming] = useState<QueryTiming | null>(null);
  const strippingRef = useRef(false);
  const lastStrippedRef = useRef<string | null>(null);
  const editorContext = useEditorContext();
  const { actingRoles } = useAuth();
  // REQ-1620: the acting role set (the meta-role under "Role: All"), as the explorer sends it.
  const roleHeader = actingRoles;
  const [page, setPage] = useState(0);
  const [pagedResponseText, setPagedResponseText] = useState<string | null>(null);

  useEffect(() => subscribeQueryStats(setQueryStats), []);

  // Restore the kept response on first editor mount, beside the query that produced it only.
  useEffect(() => {
    const editor = editorContext.responseEditor;
    const queryEditor = editorContext.queryEditor;
    if (!editor || !queryEditor) return;
    if (!editor.getValue()) {
      restoreResponse(queryEditor.getValue() ?? "").then((saved) => {
        if (saved !== null) {
          (editor as { setValue?: (v: string) => void }).setValue?.(saved);
          setResponseText(saved);
        }
      });
    }
  }, [editorContext.responseEditor, editorContext.queryEditor]);

  // Poll for response editor value since GraphiQL doesn't re-render on content change
  useEffect(() => {
    const editor = editorContext.responseEditor;
    if (!editor) return;
    /* eslint-disable-next-line react-hooks/set-state-in-effect --
       initial sync of React state from external GraphiQL editor (external-system subscription pattern) */
    setResponseText(editor.getValue() ?? "");
    const cm = (
      editor as unknown as {
        editor?: {
          on?: (event: string, cb: () => void) => void;
          off?: (event: string, cb: () => void) => void;
        };
      }
    ).editor;
    const applyStats = (text: string) => {
      setTiming(lastQueryTiming);
      try {
        const parsed = JSON.parse(text);
        const stats = parsed?.extensions?.provisa_stats ?? null;
        setCurrentQueryStats(stats);
        if (stats && parsed.extensions) {
          const ext = { ...parsed.extensions };
          delete ext.provisa_stats;
          const stripped =
            Object.keys(ext).length === 0
              ? (() => {
                  const c = { ...parsed };
                  delete c.extensions;
                  return c;
                })()
              : { ...parsed, extensions: ext };
          const strippedText = JSON.stringify(stripped, null, 2);
          if (strippedText !== text) {
            lastStrippedRef.current = strippedText;
            strippingRef.current = true;
            (editor as { setValue?: (v: string) => void }).setValue?.(strippedText);
            strippingRef.current = false;
          }
        }
      } catch {
        setCurrentQueryStats(null);
      }
    };
    const handler = () => {
      if (strippingRef.current) return;
      const val = editor.getValue() ?? "";
      setResponseText(val);
      applyStats(val);
    };
    if (cm?.on) {
      cm.on("change", handler);
      return () => cm.off?.("change", handler);
    }
    const interval = setInterval(() => {
      const val = editor.getValue() ?? "";
      setResponseText((prev) => {
        if (prev !== val && val !== lastStrippedRef.current) applyStats(val);
        return prev !== val ? val : prev;
      });
    }, 300);
    return () => clearInterval(interval);
  }, [editorContext.responseEditor]);

  // Keep the response with the query that produced it.
  useEffect(() => {
    const queryEditor = editorContext.queryEditor;
    if (responseText && queryEditor) void keepResponse(queryEditor.getValue() ?? "", responseText);
  }, [responseText, editorContext.queryEditor]);

  // Reset sort/tab/expanded rows when the response changes
  useEffect(() => {
    /* eslint-disable react-hooks/set-state-in-effect -- reset user interaction state (sort/tab/expansion/page) when underlying response data changes */
    setSortCol(null);
    setActiveTab(0);
    setPage(0);
    setPagedResponseText(null);
    /* eslint-enable react-hooks/set-state-in-effect */
  }, [responseText]);

  const displayText = pagedResponseText ?? responseText;
  const tables = useMemo(() => parseResponse(displayText), [displayText]);
  const currentTable = tables[activeTab] ?? null;
  const columns = currentTable?.columns ?? [];
  const rows = useMemo(() => currentTable?.rows ?? [], [currentTable]);

  const sortedRows = useMemo(() => {
    if (!sortCol) return rows;
    return [...rows].sort((a, b) => {
      const av = orderValue(a, sortCol);
      const bv = orderValue(b, sortCol);
      if (av == null && bv == null) return 0;
      if (av == null) return 1;
      if (bv == null) return -1;
      if (typeof av === "number" && typeof bv === "number")
        return sortDir === "asc" ? av - bv : bv - av;
      return sortDir === "asc"
        ? String(av).localeCompare(String(bv))
        : String(bv).localeCompare(String(av));
    });
  }, [rows, sortCol, sortDir]);

  const handleSort = useCallback((col: string) => {
    setSortCol((prev) => {
      if (prev === col) {
        setSortDir((d) => (d === "asc" ? "desc" : "asc"));
        return col;
      }
      setSortDir("asc");
      return col;
    });
  }, []);

  const hasData = tables.some((t) => t.columns.length > 0);

  const downloadFile = useCallback((content: string, filename: string, mime: string) => {
    const blob = new Blob([content], { type: mime });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = filename;
    a.click();
    URL.revokeObjectURL(url);
  }, []);

  const handleDownloadJSON = useCallback(() => {
    if (!responseText) return;
    downloadFile(responseText, "response.json", "application/json");
  }, [responseText, downloadFile]);

  const handleCopyJSON = useCallback(() => {
    if (!responseText) return;
    navigator.clipboard.writeText(responseText).then(() => {
      setCopiedJson(true);
      setTimeout(() => setCopiedJson(false), 2000);
    });
  }, [responseText]);

  /** The table shown, whole, as CSV: one row per item of its lists (REQ-2427). Null when the reader
   *  turns down a long one. */
  const csvOf = useCallback((): string | null => {
    const table = parseResponse(responseText)[activeTab];
    const count = flatRowCount(table);
    if (
      table.lists.size > 0 &&
      count > 10_000 &&
      !window.confirm(`A row per list item makes ${count.toLocaleString()} rows. Continue?`)
    )
      return null;
    const { columns: named, rows: written } = flatRows(table);
    return csvText(named, written);
  }, [responseText, activeTab]);

  const handleCopyCSV = useCallback(() => {
    const csv = csvOf();
    if (csv === null) return;
    void navigator.clipboard.writeText(csv).then(() => {
      setCopiedCsv(true);
      setTimeout(() => setCopiedCsv(false), 2000);
    });
  }, [csvOf]);

  const handleDownloadCSV = useCallback(() => {
    const csv = csvOf();
    if (csv === null) return;
    const filename = tables.length > 1 ? `${currentTable?.key ?? "response"}.csv` : "response.csv";
    downloadFile(csv, filename, "text/csv");
  }, [csvOf, tables, currentTable, downloadFile]);

  const fetchPage = useCallback(
    async (p: number) => {
      if (p === 0) {
        setPagedResponseText(null);
        return;
      }
      const query = editorContext.queryEditor?.getValue() ?? "";
      const varsRaw = editorContext.variableEditor?.getValue() ?? "";
      const variables = varsRaw.trim() ? JSON.parse(varsRaw) : null;
      const res = await fetch("/data/graphql", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Accept: "application/json",
          "X-Provisa-Role": roleHeader ?? "",
        },
        body: JSON.stringify({
          query: injectLimitOffset(query, PAGE_SIZE, p * PAGE_SIZE),
          variables,
        }),
      });
      setPagedResponseText(await res.text());
    },
    [editorContext.queryEditor, editorContext.variableEditor, roleHeader],
  );

  const handleNextPage = useCallback(() => {
    const next = page + 1;
    setPage(next);
    void fetchPage(next);
  }, [page, fetchPage]);

  const handlePrevPage = useCallback(() => {
    if (page === 0) return;
    const prev = page - 1;
    setPage(prev);
    void fetchPage(prev);
  }, [page, fetchPage]);

  const portalRef = useRef<HTMLElement | null>(null);
  const [portalReady, setPortalReady] = useState(false);

  useEffect(() => {
    const responseSection = document.querySelector(".graphiql-response") as HTMLElement | null;
    if (!responseSection) return;
    let wrapper = responseSection.querySelector(".response-table-wrapper") as HTMLElement | null;
    if (!wrapper) {
      wrapper = document.createElement("div");
      wrapper.className = "response-table-wrapper";
      responseSection.insertBefore(wrapper, responseSection.firstChild);
    }
    portalRef.current = wrapper;
    /* eslint-disable-next-line react-hooks/set-state-in-effect --
       portal target DOM node created imperatively on mount; flag triggers the createPortal render */
    setPortalReady(true);
  }, []);

  const overlayActive =
    (viewMode === "table" && hasData) || (viewMode === "stats" && queryStats != null);

  useEffect(() => {
    const responseSection = document.querySelector(".graphiql-response") as HTMLElement | null;
    if (!responseSection) return;
    if (overlayActive) {
      responseSection.classList.add("response-table-active");
      let el: HTMLElement | null = responseSection.parentElement;
      while (el && !el.classList.contains("graphiql-container")) {
        el.style.overflow = "hidden";
        el = el.parentElement;
      }
    } else {
      responseSection.classList.remove("response-table-active");
      let el: HTMLElement | null = responseSection.parentElement;
      while (el && !el.classList.contains("graphiql-container")) {
        el.style.overflow = "";
        el = el.parentElement;
      }
    }
  }, [overlayActive]);

  /* eslint-disable-next-line react-hooks/refs --
     portal target ref read during render to gate createPortal (standard imperative portal pattern); portalReady forces re-render after assignment */
  if (!portalReady || !portalRef.current) return null;

  return createPortal(
    <>
      <div className="response-view-toggle">
        <Tip text="JSON">
          <button
            className={viewMode === "json" ? "active" : ""}
            onClick={() => setViewMode("json")}
          >
            {"{ }"}
          </button>
        </Tip>
        <Tip text="Table" named>
          <button
            className={viewMode === "table" ? "active" : ""}
            onClick={() => setViewMode("table")}
            disabled={!hasData}
            aria-label="Table"
          >
            <svg viewBox="0 0 16 16" width="14" height="14" fill="currentColor">
              <path d="M0 2a2 2 0 0 1 2-2h12a2 2 0 0 1 2 2v12a2 2 0 0 1-2 2H2a2 2 0 0 1-2-2V2zm15 2h-4v3h4V4zm0 4h-4v3h4V8zm0 4h-4v3h3a1 1 0 0 0 1-1v-2zM10 4H6v3h4V4zm0 4H6v3h4V8zm0 4H6v3h4v-3zM5 4H1v3h4V4zm0 4H1v3h4V8zm0 4H1v2a1 1 0 0 0 1 1h3v-3z" />
            </svg>
          </button>
        </Tip>
        <Tip text="Query Stats">
          <button
            className={viewMode === "stats" ? "active" : ""}
            onClick={() => setViewMode("stats")}
            disabled={!queryStats}
          >
            ⚡
          </button>
        </Tip>
        <span className="response-toggle-separator" />
        <Tip text="Download JSON">
          <button onClick={handleDownloadJSON} disabled={!responseText}>
            <svg viewBox="0 0 16 16" width="14" height="14" fill="currentColor">
              <path d="M.5 9.9a.5.5 0 0 1 .5.5v2.5a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1v-2.5a.5.5 0 0 1 1 0v2.5a2 2 0 0 1-2 2H2a2 2 0 0 1-2-2v-2.5a.5.5 0 0 1 .5-.5z" />
              <path d="M7.646 11.854a.5.5 0 0 0 .708 0l3-3a.5.5 0 0 0-.708-.708L8.5 10.293V1.5a.5.5 0 0 0-1 0v8.793L5.354 8.146a.5.5 0 1 0-.708.708l3 3z" />
            </svg>
            {" JSON"}
          </button>
        </Tip>
        <Tip text="Copy JSON to clipboard">
          <button onClick={handleCopyJSON} disabled={!responseText}>
            {copiedJson ? (
              <svg viewBox="0 0 16 16" width="14" height="14" fill="currentColor">
                <path d="M13.854 3.646a.5.5 0 0 1 0 .708l-7 7a.5.5 0 0 1-.708 0l-3.5-3.5a.5.5 0 1 1 .708-.708L6.5 10.293l6.646-6.647a.5.5 0 0 1 .708 0z" />
              </svg>
            ) : (
              <svg viewBox="0 0 16 16" width="14" height="14" fill="currentColor">
                <path d="M4 1.5H3a2 2 0 0 0-2 2V14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V3.5a2 2 0 0 0-2-2h-1v1h1a1 1 0 0 1 1 1V14a1 1 0 0 1-1 1H3a1 1 0 0 1-1-1V3.5a1 1 0 0 1 1-1h1v-1z" />
                <path d="M9.5 1a.5.5 0 0 1 .5.5v1a.5.5 0 0 1-.5.5h-3a.5.5 0 0 1-.5-.5v-1a.5.5 0 0 1 .5-.5h3zm-3-1A1.5 1.5 0 0 0 5 1.5v1A1.5 1.5 0 0 0 6.5 4h3A1.5 1.5 0 0 0 11 2.5v-1A1.5 1.5 0 0 0 9.5 0h-3z" />
              </svg>
            )}
          </button>
        </Tip>
        <Tip text="Download CSV">
          <button data-changes="true" onClick={handleDownloadCSV} disabled={!hasData}>
            <svg viewBox="0 0 16 16" width="14" height="14" fill="currentColor">
              <path d="M.5 9.9a.5.5 0 0 1 .5.5v2.5a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1v-2.5a.5.5 0 0 1 1 0v2.5a2 2 0 0 1-2 2H2a2 2 0 0 1-2-2v-2.5a.5.5 0 0 1 .5-.5z" />
              <path d="M7.646 11.854a.5.5 0 0 0 .708 0l3-3a.5.5 0 0 0-.708-.708L8.5 10.293V1.5a.5.5 0 0 0-1 0v8.793L5.354 8.146a.5.5 0 1 0-.708.708l3 3z" />
            </svg>
            {" CSV"}
          </button>
        </Tip>
        <Tip text="Copy CSV to clipboard">
          <button data-changes="true" onClick={handleCopyCSV} disabled={!hasData}>
            {copiedCsv ? (
              <svg viewBox="0 0 16 16" width="14" height="14" fill="currentColor">
                <path d="M13.854 3.646a.5.5 0 0 1 0 .708l-7 7a.5.5 0 0 1-.708 0l-3.5-3.5a.5.5 0 1 1 .708-.708L6.5 10.293l6.646-6.647a.5.5 0 0 1 .708 0z" />
              </svg>
            ) : (
              <svg viewBox="0 0 16 16" width="14" height="14" fill="currentColor">
                <path d="M4 1.5H3a2 2 0 0 0-2 2V14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V3.5a2 2 0 0 0-2-2h-1v1h1a1 1 0 0 1 1 1V14a1 1 0 0 1-1 1H3a1 1 0 0 1-1-1V3.5a1 1 0 0 1 1-1h1v-1z" />
                <path d="M9.5 1a.5.5 0 0 1 .5.5v1a.5.5 0 0 1-.5.5h-3a.5.5 0 0 1-.5-.5v-1a.5.5 0 0 1 .5-.5h3zm-3-1A1.5 1.5 0 0 0 5 1.5v1A1.5 1.5 0 0 0 6.5 4h3A1.5 1.5 0 0 0 11 2.5v-1A1.5 1.5 0 0 0 9.5 0h-3z" />
              </svg>
            )}
          </button>
        </Tip>
      </div>
      {viewMode === "stats" && queryStats && (
        <div className="response-table-overlay">
          <div className="response-table-info">
            Query Stats — {queryStats.total_elapsed_ms} ms total
          </div>
          {queryStats.mermaid && <MermaidDiagram chart={queryStats.mermaid} />}
          <div className="response-table-scroll">
            <table className="response-table">
              <thead>
                <tr>
                  <th>field</th>
                  <th>source</th>
                  <th>strategy</th>
                  <th>ms</th>
                  <th>rows</th>
                  <th>cache</th>
                  <th>sql</th>
                </tr>
              </thead>
              <tbody>
                {queryStats.sources.map((s, i) => (
                  <>
                    <tr
                      key={i}
                      className={s.physical_sql ? "stats-row-clickable" : undefined}
                      onClick={
                        s.physical_sql
                          ? () =>
                              setExpandedStatRows((prev) => {
                                const next = new Set(prev);
                                if (next.has(i)) next.delete(i);
                                else next.add(i);
                                return next;
                              })
                          : undefined
                      }
                    >
                      <td>{s.field}</td>
                      <td>{s.source}</td>
                      <td>{s.strategy}</td>
                      <td className="stats-num">{s.elapsed_ms}</td>
                      <td className="stats-num">{s.rows}</td>
                      <td>{s.cache_hit ? "✓" : ""}</td>
                      <td>{s.physical_sql ? (expandedStatRows.has(i) ? "▲" : "▼") : ""}</td>
                    </tr>
                    {s.physical_sql && expandedStatRows.has(i) && (
                      <tr key={`${i}-sql`} className="stats-sql-row">
                        <td colSpan={7}>
                          <div className={HOVER_BAR_HOST}>
                            <pre className="stats-sql">{s.physical_sql}</pre>
                            <HoverBar>
                              <CopySymbolButton text={s.physical_sql} title="Copy SQL" />
                            </HoverBar>
                          </div>
                        </td>
                      </tr>
                    )}
                  </>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}
      {viewMode === "table" && hasData && (
        <div className="response-table-overlay">
          {tables.length > 1 && (
            <div className="response-table-tabs">
              {tables.map((t, i) => (
                <button
                  key={t.key}
                  className={`response-table-tab${i === activeTab ? " active" : ""}`}
                  onClick={() => {
                    setActiveTab(i);
                    setSortCol(null);
                    setPage(0);
                    setPagedResponseText(null);
                  }}
                >
                  {t.key}
                  <span className="response-table-tab-count">{t.rows.length}</span>
                </button>
              ))}
            </div>
          )}
          <div className="response-table-info">
            {rows.length} row{rows.length !== 1 ? "s" : ""}
            {tables.length === 1 && currentTable ? ` in ${currentTable.key}` : ""}
            {timing !== null && page === 0 && <InlineRunTimings timing={timing} />}
            {hasData && (
              <span className="response-table-pager">
                <Tip text="Previous page">
                  <button data-changes="true" onClick={handlePrevPage} disabled={page === 0}>
                    ‹
                  </button>
                </Tip>
                {` p${page + 1} `}
                <Tip text="Next page">
                  <button
                    data-changes="false"
                    onClick={handleNextPage}
                    disabled={rows.length < PAGE_SIZE}
                  >
                    ›
                  </button>
                </Tip>
              </span>
            )}
          </div>
          <div className="response-table-scroll">
            <table className="response-table">
              <thead>
                <tr>
                  {currentTable && <NestedHead lists={currentTable.lists} />}
                  {columns.map((col) => (
                    <th
                      key={col}
                      onClick={() => handleSort(col)}
                      className={sortCol === col ? "sorted" : ""}
                    >
                      {col}
                      {sortCol === col && (
                        <span className="sort-arrow">
                          {sortDir === "asc" ? " \u25B2" : " \u25BC"}
                        </span>
                      )}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {currentTable &&
                  sortedRows.map((row) => (
                    <NestedRowOf
                      key={rowKey(row)}
                      row={row}
                      columns={columns}
                      lists={currentTable.lists}
                      draw={(v) => (v != null ? String(v) : "")}
                    />
                  ))}
              </tbody>
            </table>
          </div>
        </div>
      )}
    </>,
    /* eslint-disable-next-line react-hooks/refs --
       passing the imperatively-created portal container ref to createPortal (standard portal pattern); render gated by portalReady above */
    portalRef.current,
  );
}
