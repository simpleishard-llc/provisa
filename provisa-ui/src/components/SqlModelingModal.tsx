// Copyright (c) 2026 Kenneth Stott
// Canary: 5a6c46df-f69e-4e4e-8c02-4a34f361ded7
// Canary: PLACEHOLDER
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import React, { useState, useCallback, useLayoutEffect, useMemo, useRef } from "react";
import { X, Play, History, BarChart2 } from "lucide-react";
import CodeMirror from "@uiw/react-codemirror";
import { sql, PostgreSQL } from "@codemirror/lang-sql";
import { oneDark } from "@codemirror/theme-one-dark";
import type { EditorView } from "@codemirror/view";
import { useTranslation } from "react-i18next";
import {
  ActionIcon,
  Badge,
  Button,
  Group,
  Loader,
  NumberInput,
  SegmentedControl,
  Switch,
  Tabs,
  Text,
  TextInput,
  useComputedColorScheme,
} from "@mantine/core";
import { Select } from "./Select";
import { ModalLayout } from "./modal/ModalLayout";
import { runSql, nlToSql } from "../api/admin";
import { useViewDomains } from "../lib/viewDomains";
import type { ResultRedirect } from "../types/resultRedirect";
import { useRoles, useDomains } from "../hooks/useAdminQueries";
import { useAuth } from "../context/AuthContext";
import type { Domain } from "../types/admin";
import type {
  Props,
  ResultTab,
  TopTab,
  ModelingCandidate,
  ColumnProfile,
} from "./sql-modeling/types";
import { domainToSqlName } from "../naming";
import { statementHasOwnLimit, wrapSampledSql } from "../pages/sql/sqlHelpers";
import { loadHistory, saveHistory } from "./sql-modeling/history";
import { JoinCanvas } from "./sql-modeling/JoinCanvas";
import { SchemaSidebar } from "./sql-modeling/SchemaSidebar";
import { ResultsPanel } from "./sql-modeling/ResultsPanel";
import { ProfilePanel } from "./sql-modeling/ProfilePanel";
import { CandidatesPanel } from "./sql-modeling/CandidatesPanel";
import { ErrorsPanel } from "./sql-modeling/ErrorsPanel";
import { HistoryPanel } from "./sql-modeling/HistoryPanel";
import { Tip } from "./Tip";
import { useRequiredFields } from "./form/useRequiredFields";
import { CopySymbolButton } from "./CopyButton";
import { HOVER_BAR_HOST, HoverBar } from "./HoverBar";

// ── SqlModelingModal ─────────────────────────────────────────────────────────

export function SqlModelingModal({ tables, existingRels, onClose, onPromote }: Props) {
  const { t } = useTranslation();
  // Follows the app colour scheme; undefined = CodeMirror's own light theme.
  const cmTheme = useComputedColorScheme("light") === "dark" ? oneDark : undefined;
  const [topTab, setTopTab] = useState<TopTab>("sql");
  const [sqlText, setSqlText] = useState("");
  // REQ-1620: the run-as picker previews one role's view, and starts as the selected roles: under
  // "Role: All" the whole set, offered as All.
  const { actingRoles } = useAuth();
  const [role, setRole] = useState(actingRoles ?? "");
  const { roles: roleObjs } = useRoles();
  const { domains } = useDomains();
  const roles = useMemo(() => {
    const ids = roleObjs.map((r) => ({ value: r.id, label: r.id }));
    return actingRoles?.includes(",")
      ? [{ value: actingRoles, label: t("roleSelector.all") }, ...ids]
      : ids;
  }, [roleObjs, actingRoles, t]);
  const domainMap = useMemo(
    () => Object.fromEntries(domains.map((d: Domain) => [domainToSqlName(d.id), d])),
    [domains],
  );
  const [running, setRunning] = useState(false);
  const [sampleMode, setSampleMode] = useState<"first" | "last" | "random">("first");
  const [sampleSize, setSampleSize] = useState(100);
  const [resultTab, setResultTab] = useState<ResultTab>("results");
  const [resultColumns, setResultColumns] = useState<string[]>([]);
  const [resultRows, setResultRows] = useState<Record<string, unknown>[]>([]);
  const [resultError, setResultError] = useState("");
  const [resultRedirect, setResultRedirect] = useState<ResultRedirect | null>(null);
  const [execMs, setExecMs] = useState<number | null>(null);
  const [candidates, setCandidates] = useState<ModelingCandidate[]>([]);
  const [errors, setErrors] = useState<string[]>([]);
  const [expandedDomains, setExpandedDomains] = useState<Set<string>>(new Set());
  const [expandedTables, setExpandedTables] = useState<Set<string>>(new Set());
  const [history, setHistory] = useState(loadHistory);
  const [sorts, setSorts] = useState<{ col: string; dir: "asc" | "desc" }[]>([]);
  const [filters, setFilters] = useState<Record<string, string>>({});
  const [colWidths, setColWidths] = useState<Record<string, number>>({});
  const [nlText, setNlText] = useState("");
  const [nlLoading, setNlLoading] = useState(false);
  const [nlError, setNlError] = useState("");
  const [nlStrict, setNlStrict] = useState(true);
  // REQ-2253: NL-to-SQL works only within the navbar's selected domains.
  const viewDomains = useViewDomains();
  const [nlCypher, setNlCypher] = useState("");
  // REQ-1968: Generate needs a question and Run / Extract joins need SQL, each checked when it is
  // pressed rather than by disabling the button.
  const required = useRequiredFields({ nl: nlText, sql: sqlText });
  const [page, setPage] = useState(0);
  const resizingRef = useRef<{ col: string; startX: number; startW: number } | null>(null);
  const editorViewRef = useRef<EditorView | null>(null);
  // REQ-2277: the dialog's own width decides whether the schema pane fits beside the editor: Polly
  // narrows the dialog without narrowing the window. A body that reports no width has not been laid
  // out.
  const [body, setBody] = useState<HTMLDivElement | null>(null);
  const [bodyWidth, setBodyWidth] = useState<number | null>(null);
  useLayoutEffect(() => {
    if (body === null) return undefined;
    const measure = () => setBodyWidth(body.clientWidth > 0 ? body.clientWidth : null);
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(body);
    return () => observer.disconnect();
  }, [body]);

  const sqlSchema = useMemo(() => {
    const schema: Record<string, string[] | Record<string, string[]>> = {};
    for (const t of tables) {
      const cols = t.columns.flatMap((c) =>
        c.nativeFilterType ? [c.columnName, `_nf_${c.columnName}`] : [c.columnName],
      );
      schema[t.tableName] = cols;
      if (t.alias) schema[t.alias] = cols;
      if (t.schemaName) {
        const schemaEntry = schema[t.schemaName] as Record<string, string[]> | undefined;
        if (!schemaEntry || Array.isArray(schemaEntry)) {
          schema[t.schemaName] = { [t.tableName]: cols };
        } else {
          schemaEntry[t.tableName] = cols;
        }
      }
    }
    return schema;
  }, [tables]);

  const sqlExtensions = useMemo(
    () => [sql({ dialect: PostgreSQL, schema: sqlSchema })],
    [sqlSchema],
  );

  const tableNameSet = useMemo(
    () => new Set(tables.map((t) => t.tableName.toLowerCase())),
    [tables],
  );

  // Group tables by normalized domain
  const domainGroups = useMemo(() => {
    const groups: Record<string, import("../types/admin").ListedTable[]> = {};
    for (const t of tables) {
      const d = t.domainId ? domainToSqlName(t.domainId) : "(no domain)";
      (groups[d] = groups[d] || []).push(t);
    }
    return groups;
  }, [tables]);

  const insertAtCursor = useCallback((text: string) => {
    const view = editorViewRef.current;
    if (!view) {
      setSqlText((prev) => prev + text);
      return;
    }
    const { from, to } = view.state.selection.main;
    view.dispatch({
      changes: { from, to, insert: text },
      selection: { anchor: from + text.length },
    });
    view.focus();
  }, []);

  const toggleDomain = (d: string) =>
    setExpandedDomains((prev) => {
      const next = new Set(prev);
      if (next.has(d)) next.delete(d);
      else next.add(d);
      return next;
    });

  const toggleTable = (t: string) =>
    setExpandedTables((prev) => {
      const next = new Set(prev);
      if (next.has(t)) next.delete(t);
      else next.add(t);
      return next;
    });

  const handleSort = useCallback((col: string) => {
    setSorts((prev) => {
      const idx = prev.findIndex((s) => s.col === col);
      if (idx === -1) return [...prev, { col, dir: "asc" }];
      if (prev[idx].dir === "asc")
        return prev.map((s, i) => (i === idx ? { ...s, dir: "desc" } : s));
      return prev.filter((_, i) => i !== idx); // desc → natural (remove)
    });
  }, []);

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

  const displayRows = useMemo(() => {
    const cols = resultColumns.length > 0 ? resultColumns : Object.keys(resultRows[0] ?? {});
    let rows = [...resultRows];
    for (const col of cols) {
      const f = filters[col];
      if (!f) continue;
      const lower = f.toLowerCase();
      rows = rows.filter((r) => {
        const v = r[col];
        return v != null && String(v).toLowerCase().includes(lower);
      });
    }
    if (sorts.length > 0) {
      rows.sort((a, b) => {
        for (const { col, dir } of sorts) {
          const av = a[col],
            bv = b[col];
          if (av == null && bv == null) continue;
          let cmp: number;
          if (av == null) {
            cmp = 1;
          } else if (bv == null) {
            cmp = -1;
          } else if (typeof av === "number" && typeof bv === "number") {
            cmp = av - bv;
          } else {
            cmp = String(av).localeCompare(String(bv));
          }
          if (cmp !== 0) return dir === "asc" ? cmp : -cmp;
        }
        return 0;
      });
    }
    return rows;
  }, [resultRows, resultColumns, filters, sorts]);

  const handleDownloadCsv = useCallback(() => {
    const cols = resultColumns.length > 0 ? resultColumns : Object.keys(resultRows[0] ?? {});
    const escape = (v: unknown) => {
      const s = v == null ? "" : String(v);
      return s.includes(",") || s.includes('"') || s.includes("\n")
        ? `"${s.replace(/"/g, '""')}"`
        : s;
    };
    const lines = [cols.map(escape).join(",")];
    for (const row of displayRows) lines.push(cols.map((c) => escape(row[c])).join(","));
    const blob = new Blob([lines.join("\n")], { type: "text/csv" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = "results.csv";
    a.click();
    URL.revokeObjectURL(url);
  }, [displayRows, resultColumns, resultRows]);

  const profile = useMemo((): ColumnProfile[] => {
    if (resultRows.length === 0) return [];
    const cols = resultColumns.length > 0 ? resultColumns : Object.keys(resultRows[0] ?? {});
    return cols.map((col) => {
      const vals = resultRows.map((r) => r[col]);
      const nullCount = vals.filter((v) => v === null || v === undefined).length;
      const blankCount = vals.filter((v) => typeof v === "string" && v.trim() === "").length;
      const nonNull = vals.filter((v) => v !== null && v !== undefined);
      const freq: Map<string, number> = new Map();
      for (const v of vals) {
        const k = v === null || v === undefined ? "NULL" : String(v);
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
  }, [resultRows, resultColumns]);

  const handleDownloadProfile = useCallback(() => {
    const blob = new Blob([JSON.stringify(profile, null, 2)], { type: "application/json" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = "profile.json";
    a.click();
    URL.revokeObjectURL(url);
  }, [profile]);

  // The NL box's SQL, from Enter or the button. nlToSql answers a failure as its error.
  const generateSql = async () => {
    if (!role) return;
    setNlLoading(true);
    setNlError("");
    setNlCypher("");
    try {
      const result = await nlToSql(nlText.trim(), role, nlStrict, viewDomains);
      if (result.error) {
        setNlError(result.error);
      } else {
        setSqlText(result.sql);
        setNlCypher(result.cypher ?? "");
      }
    } finally {
      setNlLoading(false);
    }
  };

  const handleRun = useCallback(async () => {
    if (!sqlText.trim() || !role) return;
    setRunning(true);
    setResultError("");
    const t0 = performance.now();
    const inner = sqlText.trim().replace(/;+$/, "");
    const sampledSql = wrapSampledSql(inner, sampleMode, sampleSize);
    let result: Awaited<ReturnType<typeof runSql>>;
    try {
      result = await runSql(sampledSql, role);
    } finally {
      setRunning(false);
    }
    const durationMs = Math.round(performance.now() - t0);
    setExecMs(durationMs);
    setResultRedirect(result.redirect ?? null);
    if (result.error) {
      setResultError(result.error);
      setResultColumns([]);
      setResultRows([]);
    } else {
      setResultColumns(result.columns);
      setResultRows(result.rows);
    }
    setSorts([]);
    setFilters({});
    setColWidths({});
    setPage(0);
    setResultTab("results");
    const entry = {
      sql: sqlText.trim(),
      role,
      executedAt: Date.now(),
      durationMs,
      rowCount: result.error ? 0 : result.rows.length,
      error: result.error ?? "",
    };
    setHistory((prev) => {
      const next = [entry, ...prev.filter((h) => h.sql !== entry.sql || h.role !== entry.role)];
      saveHistory(next);
      return next;
    });
  }, [sqlText, role, sampleMode, sampleSize]);

  const splitTopLevelAnd = (clause: string): string[] => {
    const parts: string[] = [];
    let depth = 0,
      start = 0,
      i = 0;
    while (i < clause.length) {
      const ch = clause[i];
      if (ch === "(") {
        depth++;
        i++;
        continue;
      }
      if (ch === ")") {
        depth--;
        i++;
        continue;
      }
      if (depth === 0 && /^and\b/i.test(clause.slice(i))) {
        parts.push(clause.slice(start, i).trim());
        i += 3;
        start = i;
        continue;
      }
      i++;
    }
    parts.push(clause.slice(start).trim());
    return parts.filter(Boolean);
  };

  const handleExtractJoins = useCallback(() => {
    const aliasMap: Record<string, string> = {};
    // matches: FROM/JOIN [schema.]table [alias] — handles double-quoted identifiers
    const tableRefRe =
      /(?:from|join)\s+(?:(?:"[^"]+"|[\w$]+)\.)?(?:"([^"]+)"|([\w$]+))(?:\s+(?:as\s+)?(?!"[^"]*")([\w$]+))?/gi;
    let m: RegExpExecArray | null;
    while ((m = tableRefRe.exec(sqlText)) !== null) {
      const tbl = (m[1] || m[2]).toLowerCase();
      const alias = (m[3] || tbl).toLowerCase();
      aliasMap[alias] = tbl;
      aliasMap[tbl] = tbl;
    }
    const colRef = String.raw`(?:"[^"]+"|[\w$]+)\.(?:"[^"]+"|[\w$]+)`;
    const castRef = String.raw`cast\s*\(\s*${colRef}\s+as\s+[\w$]+\s*\)`;
    const colRefCapture = String.raw`(?:(?:"([^"]+)"|([\w$]+))\.(?:"([^"]+)"|([\w$]+)))`;
    const castRefCapture = String.raw`cast\s*\(\s*(?:(?:"([^"]+)"|([\w$]+))\.(?:"([^"]+)"|([\w$]+)))\s+as\s+[\w$]+\s*\)`;
    const stripCast = (s: string): [string, string] | null => {
      const t = s.trim();
      const cm = new RegExp(`^${castRefCapture}$`, "i").exec(t);
      if (cm) return [cm[1] || cm[2], cm[3] || cm[4]];
      const pm = new RegExp(`^${colRefCapture}$`).exec(t);
      if (pm) return [pm[1] || pm[2], pm[3] || pm[4]];
      return null;
    };
    const eqToken = `(?:${castRef}|${colRef})`;
    const eqRe = new RegExp(`^(${eqToken})\\s*=\\s*(${eqToken})$`, "i");
    const newCandidates: ModelingCandidate[] = [];
    const newErrors: string[] = [];
    const findExisting = (
      lt: string,
      lc: string,
      rt: string,
      rc: string,
    ): import("../types/admin").Relationship | undefined =>
      existingRels.find(
        (r) =>
          (r.sourceTableName === lt &&
            r.sourceColumn === lc &&
            r.targetTableName === rt &&
            r.targetColumn === rc) ||
          (r.sourceTableName === rt &&
            r.sourceColumn === rc &&
            r.targetTableName === lt &&
            r.targetColumn === lc),
      );
    const onBlockRe =
      /\bon\s+(.*?)(?=\s+(?:inner|left|right|full|cross|join|where|group|order|having|limit)\b|$)/gi;
    while ((m = onBlockRe.exec(sqlText)) !== null) {
      for (const cond of splitTopLevelAnd(m[1].trim())) {
        const eq = eqRe.exec(cond.trim());
        if (!eq) {
          newErrors.push(cond.trim());
          continue;
        }
        const lhs = stripCast(eq[1]);
        const rhs = stripCast(eq[2]);
        if (!lhs || !rhs) {
          newErrors.push(cond.trim());
          continue;
        }
        const [la, lc] = lhs,
          [ra, rc] = rhs;
        const lt = aliasMap[la.toLowerCase()] || la.toLowerCase();
        const rt = aliasMap[ra.toLowerCase()] || ra.toLowerCase();
        const existingRel = findExisting(lt, lc, rt, rc);
        if (existingRel) continue;
        newCandidates.push({
          id: `${lt}-${lc}-to-${rt}`,
          sourceTable: lt,
          sourceCol: lc,
          targetTable: rt,
          targetCol: rc,
          cardinality: "many-to-one",
          promoted: false,
        });
      }
    }
    setCandidates(newCandidates);
    setErrors(newErrors);
    setResultTab(newErrors.length > 0 && newCandidates.length === 0 ? "errors" : "candidates");
  }, [sqlText, existingRels]);

  const handlePromote = useCallback(
    async (idx: number) => {
      if (!onPromote) return;
      await onPromote(candidates[idx]);
      setCandidates((prev) => prev.map((c, i) => (i === idx ? { ...c, promoted: true } : c)));
    },
    [candidates, onPromote],
  );

  return (
    <ModalLayout
      opened
      onClose={onClose}
      withCloseButton={false}
      centered
      size="90vw"
      // The workbench fills the dialog and lays out its own panes, toolbar and scrolling.
      fill
      flush
      styles={{ content: { height: "90vh", maxHeight: "90vh" } }}
    >
      <>
        {/* Header */}
        <Group
          justify="space-between"
          wrap="nowrap"
          style={{
            padding: "0.75rem 1rem",
            borderBottom: "1px solid var(--border)",
            flexShrink: 0,
          }}
        >
          <Group gap="0.25rem 0.75rem" style={{ flex: 1, minWidth: 0 }}>
            <Text fw={600} size="0.9rem" style={{ letterSpacing: "0.02em" }}>
              {t("sqlModelingModal.title")}
            </Text>
            <Text c="dimmed" size="0.75rem">
              {t("sqlModelingModal.description")}
            </Text>
            <SegmentedControl
              size="xs"
              value={topTab}
              onChange={(v) => setTopTab(v as TopTab)}
              data={[
                { value: "sql", label: t("sqlModelingModal.tabSql") },
                { value: "canvas", label: t("sqlModelingModal.tabCanvas") },
              ]}
              data-testid="sql-modeling-top-tab"
            />
          </Group>
          <ActionIcon
            variant="subtle"
            color="gray"
            aria-label={t("sqlModelingModal.close")}
            onClick={onClose}
            style={{ flexShrink: 0 }}
            data-testid="sql-modeling-close"
          >
            <X size={14} />
          </ActionIcon>
        </Group>

        {/* Body: sidebar + right pane */}
        <div
          ref={setBody}
          style={{ display: "flex", flex: 1, overflow: "hidden" }}
          data-testid="sql-modeling-body"
        >
          <SchemaSidebar
            rowWidth={bodyWidth}
            domainGroups={domainGroups}
            expandedDomains={expandedDomains}
            toggleDomain={toggleDomain}
            domainMap={domainMap}
            expandedTables={expandedTables}
            toggleTable={toggleTable}
            topTab={topTab}
            insertAtCursor={insertAtCursor}
          />

          {/* Right pane */}
          <div style={{ flex: 1, display: "flex", flexDirection: "column", overflow: "hidden" }}>
            <div
              style={{
                display: topTab === "canvas" ? "flex" : "none",
                flex: 1,
                overflow: "hidden",
                flexDirection: "column",
              }}
            >
              <JoinCanvas
                tables={tables}
                existingRels={existingRels}
                onGenerateSql={(generatedSql) => {
                  setSqlText(generatedSql);
                  setTopTab("sql");
                }}
              />
            </div>

            <div
              style={{
                display: topTab === "sql" ? "flex" : "none",
                flex: 1,
                // Where the wrapped toolbars leave the results too little height, the pane scrolls.
                overflowX: "hidden",
                overflowY: "auto",
                flexDirection: "column",
              }}
            >
              <>
                {/* NL prompt bar */}
                <Group
                  gap="0.5rem"
                  style={{
                    padding: "0.4rem 0.75rem",
                    borderBottom: "1px solid var(--border)",
                    flexShrink: 0,
                    background: "var(--surface)",
                  }}
                >
                  <Tip text={nlError || undefined}>
                    <TextInput
                      // Needed only by Generate: marked when Generate (or Enter) finds it empty,
                      // never on leaving it (no marker, no blur). Red also on the server's
                      // refusal, whose words are in the Tip.
                      {...required.field("nl")}
                      required={false}
                      onBlur={undefined}
                      error={required.errorOf("nl") || nlError !== ""}
                      value={nlText}
                      placeholder={t("sqlModelingModal.nlPlaceholder")}
                      aria-label={t("sqlModelingModal.nlPlaceholder")}
                      onChange={(e) => {
                        setNlText(e.target.value);
                        setNlError("");
                      }}
                      onKeyDown={(e) => {
                        if (e.key !== "Enter" || nlLoading || !required.validate(["nl"])) return;
                        void generateSql();
                      }}
                      rightSection={nlLoading ? <Loader size="xs" /> : null}
                      disabled={nlLoading}
                      aria-busy={nlLoading}
                      size="xs"
                      style={{ flex: "1 1 12rem", minWidth: 0 }}
                      data-testid="sql-modeling-nl-input"
                    />
                  </Tip>
                  <Tip text={t("sqlEditorPanel.nlStrictHint")}>
                    <Switch
                      size="xs"
                      label={t("sqlEditorPanel.nlStrict")}
                      checked={nlStrict}
                      onChange={(e) => setNlStrict(e.currentTarget.checked)}
                      data-testid="sql-modeling-nl-strict-toggle"
                      style={{ whiteSpace: "nowrap" }}
                    />
                  </Tip>
                  <Button
                    data-changes="true"
                    size="xs"
                    loading={nlLoading}
                    onClick={() => {
                      if (nlLoading || !required.validate(["nl"])) return;
                      void generateSql();
                    }}
                    data-testid="sql-modeling-generate-sql"
                  >
                    {nlLoading
                      ? t("sqlModelingModal.generating")
                      : t("sqlModelingModal.generateSql")}
                  </Button>
                  {nlCypher && (
                    <Group gap={4} wrap="nowrap">
                      <Tip text={nlCypher}>
                        <Badge
                          variant="light"
                          size="sm"
                          data-testid="sql-modeling-nl-cypher-badge"
                          style={{ maxWidth: "300px" }}
                        >
                          {t("navBar.itemCypher")}
                        </Badge>
                      </Tip>
                      <CopySymbolButton
                        text={nlCypher}
                        title={t("nlPage.copyQuery", { label: "Cypher" })}
                        testId="sql-modeling-copy-cypher"
                      />
                    </Group>
                  )}
                </Group>

                {/* Editor */}
                <div
                  style={{
                    flex: "0 0 220px",
                    overflow: "hidden",
                    borderBottom: "1px solid var(--border)",
                    position: "relative",
                  }}
                  className={HOVER_BAR_HOST}
                >
                  <CodeMirror
                    value={sqlText}
                    height="220px"
                    theme={cmTheme}
                    extensions={sqlExtensions}
                    onChange={(v) => setSqlText(v)}
                    onCreateEditor={(view) => {
                      editorViewRef.current = view;
                      required.field("sql").ref(view.contentDOM);
                    }}
                    style={{ fontSize: "0.8rem" }}
                  />
                  <HoverBar
                    testId="sql-modeling-canvas-bar"
                    label={t("canvasControls.toolbarLabel")}
                  >
                    <CopySymbolButton
                      text={sqlText}
                      title={t("sqlModelingModal.copySql")}
                      testId="sql-modeling-copy-sql"
                    />
                  </HoverBar>
                </div>
                {required.errorOf("sql") !== undefined && (
                  <Text
                    size="xs"
                    c="red"
                    px="0.75rem"
                    pt="0.25rem"
                    data-testid="sql-modeling-sql-required"
                  >
                    {required.errorOf("sql")}
                  </Text>
                )}

                {/* Toolbar */}
                <Group
                  gap="0.5rem"
                  style={{
                    padding: "0.4rem 0.75rem",
                    borderBottom: "1px solid var(--border)",
                    flexShrink: 0,
                    background: "var(--surface)",
                  }}
                >
                  <Button
                    size="xs"
                    leftSection={<Play size={11} />}
                    onClick={() => {
                      if (!required.validate(["sql"])) return;
                      void handleRun();
                    }}
                    loading={running}
                    data-changes="true"
                    data-testid="sql-modeling-run"
                  >
                    {running ? t("sqlModelingModal.runningLabel") : t("sqlModelingModal.run")}
                  </Button>
                  {/* A statement with its own LIMIT runs as written: the sample controls do not apply. */}
                  {!statementHasOwnLimit(sqlText) && (
                    <>
                      <Select
                        size="xs"
                        aria-label={t("sqlModelingModal.sampleModeLabel")}
                        value={sampleMode}
                        onChange={(v) => v && setSampleMode(v as "first" | "last" | "random")}
                        allowDeselect={false}
                        data={[
                          { value: "first", label: t("sqlModelingModal.sampleModeFirst") },
                          { value: "last", label: t("sqlModelingModal.sampleModeLast") },
                          { value: "random", label: t("sqlModelingModal.sampleModeRandom") },
                        ]}
                        w={100}
                        data-testid="sql-modeling-sample-mode"
                      />
                      <Tip text={t("sqlModelingModal.sampleSizeLabel")} named>
                        <NumberInput
                          size="xs"
                          value={sampleSize}
                          min={1}
                          max={10000}
                          onChange={(v) =>
                            setSampleSize(Math.max(1, typeof v === "number" ? v : 100))
                          }
                          aria-label={t("sqlModelingModal.sampleSizeLabel")}
                          w={70}
                          data-testid="sql-modeling-sample-size"
                        />
                      </Tip>
                    </>
                  )}
                  <Select
                    size="xs"
                    aria-label={t("sqlModelingModal.roleLabel")}
                    value={role}
                    onChange={(v) => v && setRole(v)}
                    allowDeselect={false}
                    data={roles}
                    w={120}
                    data-testid="sql-modeling-role"
                  />
                  <Button
                    size="xs"
                    variant="default"
                    style={{ marginInlineStart: "auto" }}
                    onClick={() => {
                      if (!required.validate(["sql"])) return;
                      handleExtractJoins();
                    }}
                    data-testid="sql-modeling-extract-joins"
                  >
                    {t("sqlModelingModal.extractJoins")}
                  </Button>
                </Group>

                {/* Results tabs + content */}
                <div
                  style={{
                    flex: 1,
                    minHeight: "16rem",
                    display: "flex",
                    flexDirection: "column",
                    overflow: "hidden",
                  }}
                >
                  <Tabs
                    value={resultTab}
                    onChange={(v) => v && setResultTab(v as ResultTab)}
                    keepMounted={false}
                    variant="outline"
                  >
                    <Group
                      justify="space-between"
                      style={{
                        borderBottom: "1px solid var(--border)",
                        flexShrink: 0,
                        background: "var(--surface)",
                      }}
                    >
                      <Tabs.List style={{ border: "none" }}>
                        {(
                          ["results", "profile", "candidates", "errors", "history"] as ResultTab[]
                        ).map((tab) => {
                          const count =
                            tab === "results"
                              ? resultRows.length
                              : tab === "profile"
                                ? profile.length
                                : tab === "candidates"
                                  ? candidates.length
                                  : tab === "errors"
                                    ? errors.length
                                    : history.length;
                          return (
                            <Tabs.Tab
                              key={tab}
                              value={tab}
                              leftSection={
                                tab === "history" ? (
                                  <History size={11} />
                                ) : tab === "profile" ? (
                                  <BarChart2 size={11} />
                                ) : undefined
                              }
                              rightSection={
                                count > 0 ? (
                                  <Badge
                                    size="xs"
                                    circle
                                    color={tab === "errors" ? "red" : "var(--primary)"}
                                  >
                                    {count}
                                  </Badge>
                                ) : undefined
                              }
                              data-testid={`sql-modeling-tab-${tab}`}
                            >
                              {t(
                                `sqlModelingModal.tab${tab.charAt(0).toUpperCase()}${tab.slice(1)}`,
                              )}
                            </Tabs.Tab>
                          );
                        })}
                      </Tabs.List>
                      {execMs !== null && (
                        <Text size="0.7rem" c="dimmed" style={{ paddingInlineEnd: "0.75rem" }}>
                          {t("sqlModelingModal.execMs", { ms: execMs })}
                        </Text>
                      )}
                    </Group>
                  </Tabs>

                  <div style={{ flex: 1, overflow: "auto" }}>
                    {resultTab === "results" && (
                      <ResultsPanel
                        resultError={resultError}
                        resultRedirect={resultRedirect}
                        resultRows={resultRows}
                        resultColumns={resultColumns}
                        displayRows={displayRows}
                        page={page}
                        setPage={setPage}
                        sorts={sorts}
                        colWidths={colWidths}
                        filters={filters}
                        setFilters={setFilters}
                        handleSort={handleSort}
                        handleResizeStart={handleResizeStart}
                        handleDownloadCsv={handleDownloadCsv}
                        sqlText={sqlText}
                      />
                    )}
                    {resultTab === "profile" && (
                      <ProfilePanel
                        profile={profile}
                        resultRows={resultRows}
                        handleDownloadProfile={handleDownloadProfile}
                      />
                    )}
                    {resultTab === "candidates" && (
                      <CandidatesPanel
                        candidates={candidates}
                        setCandidates={setCandidates}
                        tableNameSet={tableNameSet}
                        onPromote={onPromote}
                        handlePromote={handlePromote}
                      />
                    )}
                    {resultTab === "errors" && <ErrorsPanel errors={errors} />}
                    {resultTab === "history" && (
                      <HistoryPanel
                        history={history}
                        setSqlText={setSqlText}
                        setRole={setRole}
                        setResultTab={setResultTab}
                      />
                    )}
                  </div>
                </div>
              </>
            </div>
          </div>
        </div>
      </>
    </ModalLayout>
  );
}
