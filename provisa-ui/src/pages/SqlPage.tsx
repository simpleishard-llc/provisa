// Copyright (c) 2026 Kenneth Stott
// Canary: d4f9e388-0149-4766-b2aa-9a87874b2e9c
// Canary: PLACEHOLDER
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { hasNoStatement } from "../lib/noStatement";
import { useRegionChoice, useRegionChoices } from "../hooks/useRegionQueries";
import { useNavPayload } from "../hooks/useNavPayload";
import { useEditorInsert } from "../lib/editorInsert";
import { useBringDomains, useOutsideNames, useSelectionNarrows } from "../hooks/useQueryDomains";
import { useModelNames } from "../api/modelNames";
import { sqlNames, type SqlRelation } from "../lib/queryNames/sql";
import { outsideDomainsMarks } from "../components/explore/outsideDomainsMarks";
import { useState, useCallback, useMemo, useRef, useEffect } from "react";
import { useNavigate } from "react-router-dom";
import { get as idbGet, set as idbSet, del as idbDel } from "idb-keyval";
import { sql, PostgreSQL } from "@codemirror/lang-sql";
import { EditorView } from "@codemirror/view";
import { Button, Drawer, Group, SegmentedControl, Checkbox, Text, Title } from "@mantine/core";
import { useTranslation } from "react-i18next";
import { useDomainFilter } from "../context/DomainFilterContext";
import { useAuth } from "../context/AuthContext";
import { explainSql, runSqlEach, splitSql } from "../api/admin";
import type { ExplainResponse } from "../api/admin";
import {
  useRoles,
  useDomains,
  useTables,
  useRelationships,
  useMetrics,
  useRegisterTable,
  useUpdateTable,
} from "../hooks/useAdminQueries";
import type { ListedTable, RegisteredTable } from "../types/admin";
import { DERIVED_SOURCE_ID } from "../types/admin";
import { useCapability } from "../hooks/useCapability";
import { tabResultsKey, tabSqlKey, tabNlKey } from "./sql/types";
import { kept, restored, type KeptResult } from "../lib/resultWithQuery";
import type { ResultTab, TopTab, SqlTab, SqlResults, ViewColumnConfig } from "./sql/types";
import { useScreenEditor } from "../mcp/screenState";
import { useResultsGrid } from "./sql/useResultsGrid";
import { loadHistory, saveHistory } from "./sql/historyHelpers";
import { autoAliasConflicts, parseSemanticMetricQuery, wrapSampledSql } from "./sql/sqlHelpers";
import { prettifySql } from "./sql/prettifySql";
import { newTabId, emptyTab, loadTabsMeta, persistTabsMeta, nextTabTitle } from "./sql/tabHelpers";
import { listingDomains } from "./metrics/metricDomains";
import { SchemaBrowser } from "./sql/SchemaBrowser";
import { ExploreMain, ExploreShell, ExploreStack } from "../components/explore/ExploreShell";
import { JoinCanvas } from "./sql/JoinCanvas";
import { SqlEditorPanel } from "./sql/SqlEditorPanel";
import { ResultsPanel } from "./sql/ResultsPanel";
import {
  joinStatements,
  sampleTaken,
  toStatementResult,
  type StatementResult,
} from "./sql/statementResults";
import { ViewModal } from "./sql/ViewModal";
import type { Registration } from "./tables/draftTable";
import { domainToSqlName } from "../naming";
import { timesOffered, withTimeTravel } from "./sql/timeTravelArgs";
import { getStored, removeStored, setStored } from "../lib/browserStorage";

// A tab's result fields that are absent until it runs, held as one constant each so the grid sees
// the same value from render to render.
const NO_COLUMN_TYPES: Record<string, string | null> = {};
const NO_STATEMENTS: StatementResult[] = [];

// ── SqlPage ──────────────────────────────────────────────────────────────────

export function SqlPage() {
  const { t } = useTranslation();
  const { checkedDomains, ensureDomainChecked } = useDomainFilter();
  const navigate = useNavigate();
  const canCreateView = useCapability("create_view");
  const canRequestView = useCapability("query_development");
  const { role: authRole, selectedRoles, actingRoles } = useAuth();
  const { roles: rolesData } = useRoles();
  const { domains: domainsData } = useDomains();
  const { tables: tablesData, loading: tablesLoading, refetch: refetchTables } = useTables();
  const { refetch: refetchRelationships } = useRelationships();
  const { metrics, loading: metricsLoading } = useMetrics();
  const { registerTable } = useRegisterTable();
  const { updateTable } = useUpdateTable();
  const [viewModal, setViewModal] = useState(false);
  const [viewId, setViewId] = useState("");
  const [viewDescription, setViewDescription] = useState("");
  // REQ-1921: a view created here starts in the region the operator is connected to; they may
  // change it or choose No region. No regions: no field, and the view is saved with none.
  const regionChoices = useRegionChoices();
  // Each opening of the dialog starts the view in the connected region again.
  const [viewOpenings, setViewOpenings] = useState(0);
  const [viewRegion, setViewRegion] = useRegionChoice(regionChoices.connected, viewOpenings);
  const [viewDomainId, setViewDomainId] = useState("");
  const [viewSaving, setViewSaving] = useState(false);
  const [viewMsg, setViewMsg] = useState("");
  const [viewColumns, setViewColumns] = useState<ViewColumnConfig[]>([]);
  const [savedViewId, setSavedViewId] = useState<number | null>(null);
  // REQ-1322: read-only expansion preview + one-way detach for metric-referencing SQL.
  const [expansionOpen, setExpansionOpen] = useState(false);
  const [expansionText, setExpansionText] = useState("");
  const [expansionLoading, setExpansionLoading] = useState(false);
  // REQ-1318: pure semantic metric queries can save as a metric view.
  const [saveAsMetricView, setSaveAsMetricView] = useState(true);
  const tables = tablesData;
  const [topTab, setTopTab] = useState<TopTab>("sql");
  // Set from a navigation hand-off (useNavPayload below), never read from location.state in
  // render: a handled payload is removed from the history entry.
  const [viewTable, setViewTable] = useState<RegisteredTable | null>(null);

  // Query tabs. Working state (sqlText/nlText/result*) mirrors the active tab; inactive
  // tabs retain their content in the `tabs` array and are persisted per-tab.
  const initialTabs = useMemo(() => loadTabsMeta(), []);
  const active0 = initialTabs.tabs.find((t) => t.id === initialTabs.activeId)!;
  const [tabs, setTabs] = useState<SqlTab[]>(initialTabs.tabs);
  const [activeTabId, setActiveTabId] = useState<string>(initialTabs.activeId);

  const [sqlText, setSqlText] = useState(active0.sqlText);
  // REQ-2115: Polly's read_screen reads the statement and the open tab from here.
  useScreenEditor("/sql", {
    language: "sql",
    text: sqlText,
    tab: tabs.find((t) => t.id === activeTabId)!.title,
  });
  const [role, setRole] = useState("org_admin");
  // REQ-1163: the time pickers' last picks -- as of a time on each relation's valid time, as
  // recorded at a time -- each an ISO 8601 time, or none. A pick is written into the statement as
  // the arguments of each relation that travels in time (timeTravelArgs); the text is what runs.
  const [asOf, setAsOf] = useState<string | null>(null);
  const [asRecorded, setAsRecorded] = useState<string | null>(null);
  // REQ-2083: the values of the next run's $1…$n placeholders, handed by a tour step that took
  // them from an earlier answer; sent with that run, then dropped.
  const [boundParams, setBoundParams] = useState<string[]>([]);
  // REQ-1620: under the app-wide "Role: All" the acting set is EVERY active role, sent as one
  // comma-separated X-Provisa-Role so the union of their visibility is queryable. The picker
  // offers that set as its own entry; picking a single role previews that role alone.
  const allRolesValue = useMemo(() => selectedRoles.map((r) => r.id).join(","), [selectedRoles]);
  // The role ids (a new view's default visibleTo); the picker's options add the "All" entry.
  const roles = useMemo(
    () => (rolesData.length ? rolesData.map((r) => r.id) : ["org_admin"]),
    [rolesData],
  );
  // REQ-2010, REQ-2057: a set of roles a demo's tour hands over (reviewer,region__eu), offered as
  // its own entry beside the roles.
  const [handedRole, setHandedRole] = useState<string | null>(null);
  const roleOptions = useMemo(
    () => [
      ...(allRolesValue.includes(",")
        ? [{ value: allRolesValue, label: t("roleSelector.all") }]
        : []),
      ...(handedRole !== null && handedRole !== allRolesValue
        ? [{ value: handedRole, label: handedRole.split(",").join(" + ") }]
        : []),
      ...roles,
    ],
    [roles, allRolesValue, handedRole, t],
  );
  const roleIds = useMemo(
    () => roleOptions.map((r) => (typeof r === "string" ? r : r.value)),
    [roleOptions],
  );
  // REQ-1013: the SQL Explorer's "run as" picker is a preview tool separate from the app-wide
  // role switcher (RoleSelector / useAuth().role), which is what Cypher and GraphQL send as
  // X-Provisa-Role. Defaulting to an arbitrary roles[0] instead of the caller's own acting role
  // reproduced the same spurious V003 "column not visible" errors the placeholder-"org_admin" default
  // did — just for a different, still-wrong role. Seed from the caller's own role, once, so the
  // SQL Explorer starts in agreement with every other query surface; the picker can still be
  // changed to preview another role's visibility, and that choice must not be overwritten once
  // roles/authRole finish loading (they can resolve after this effect's own settle).
  const roleInitialized = useRef(false);
  /* eslint-disable react-hooks/set-state-in-effect -- syncing the picker to the roles list
     (existing role removed) and, once, to the caller's own acting role once it resolves */
  useEffect(() => {
    if (roleInitialized.current) {
      if (!roleIds.includes(role)) setRole(roleIds[0] ?? role);
      return;
    }
    if (!rolesData.length || authRole === null) return;
    roleInitialized.current = true;
    // "Role: All" seeds the whole set, never its first member: the first role by id (analyst
    // in the demo) cannot see columns the union can, and the server refused the run (V003).
    setRole(
      allRolesValue.includes(",")
        ? allRolesValue
        : roleIds.includes(authRole.id)
          ? authRole.id
          : roleIds[0],
    );
  }, [roleIds, role, rolesData.length, authRole, allRolesValue]);
  /* eslint-enable react-hooks/set-state-in-effect */
  const [running, setRunning] = useState(false);
  // The run still out, which Stop aborts; and whether the last run was stopped before it answered.
  const runRef = useRef<AbortController | null>(null);
  // The tab whose last run had no statement in its editor: its results say so.
  const [noQueryTab, setNoQueryTab] = useState<string | null>(null);
  const [stopped, setStopped] = useState(false);
  const [sampleMode, setSampleMode] = useState<"first" | "last" | "random">("first");
  const [sampleSize, setSampleSize] = useState(100);
  const [resultTab, setResultTab] = useState<ResultTab>("results");
  // Each tab owns its results; what is shown is the active tab's. A run writes into the tab that
  // started it and the kept results hydrate into each tab's own slot, so a result that arrives
  // late (a run finishing after a switch, the kept results read after a hand-off) never lands
  // under another tab's query.
  const activeTab = useMemo(() => tabs.find((t) => t.id === activeTabId)!, [tabs, activeTabId]);
  const resultColumns = activeTab.resultColumns;
  const resultRows = activeTab.resultRows;
  const resultError = activeTab.resultError;
  const execMs = activeTab.execMs;
  // A tab that has not run has none of the fields below (SqlTab marks them optional): no redirect,
  // one answer rather than a batch, rows that are the whole answer. REQ-1937: a tab restored from
  // storage has no column types, and its filters are typed from the values.
  const resultRedirect = activeTab.resultRedirect ?? null;
  const resultColumnTypes = activeTab.resultColumnTypes ?? NO_COLUMN_TYPES;
  const resultPartial = activeTab.resultPartial ?? false;
  // REQ-2430: absent, as resultPartial is, on a tab that has not run.
  const resultSample = activeTab.resultSample ?? null;
  const statements = activeTab.statements ?? NO_STATEMENTS;
  const statementIndex = activeTab.statementIndex ?? 0;
  const updateTab = useCallback((id: string, patch: Partial<SqlTab>) => {
    setTabs((prev) => prev.map((t) => (t.id === id ? { ...t, ...patch } : t)));
  }, []);
  const [statsEnabled, setStatsEnabled] = useState(() => getStored("sql:statsEnabled") === "true");
  const [queryStats, setQueryStats] = useState<unknown>(null);
  // REQ-1519: the plan Analyze last described, and the reason a description was refused.
  const [analyzePlan, setAnalyzePlan] = useState<ExplainResponse | null>(null);
  const [analyzeError, setAnalyzeError] = useState("");
  // REQ-1519: the statements Analyze is asking the reader to choose from (several in the editor).
  const [analyzeChoices, setAnalyzeChoices] = useState<string[] | null>(null);
  const [analyzing, setAnalyzing] = useState(false);
  const [errors, _setErrors] = useState<string[]>([]);
  const [expandedDomains, setExpandedDomains] = useState<Set<string>>(new Set());
  const [expandedTables, setExpandedTables] = useState<Set<string>>(new Set());
  const [domainPages, setDomainPages] = useState<Record<string, number>>({});
  const [history, setHistory] = useState<ReturnType<typeof loadHistory>>(loadHistory);
  const [copied, setCopied] = useState(false);
  const [sidebarOpen, setSidebarOpen] = useState(true);
  const editorViewRef = useRef<EditorView | null>(null);
  // The statement a hand-off asked to run, until the working state holds it and it is run.
  const pendingAutoRunRef = useRef<string | null>(null);
  const [nlText, setNlText] = useState(active0.nlText);
  const [nlLoading, setNlLoading] = useState(false);
  const [nlError, setNlError] = useState("");
  // The tabs that ran since mount: the kept results read at mount are older than their runs.
  const ranTabs = useRef(new Set<string>());
  // The active tab and the editor's text, for the kept results that arrive after a change.
  const activeTabIdRef = useRef(activeTabId);
  const sqlTextRef = useRef(sqlText);
  useEffect(() => {
    activeTabIdRef.current = activeTabId;
    sqlTextRef.current = sqlText;
  }, [activeTabId, sqlText]);
  // Each tab's query that produced the results it holds: kept with them, so they are restored
  // only beside it.
  const resultQueries = useRef(new Map<string, string>());

  // Hydrate each tab's last-run results from IndexedDB on mount.
  useEffect(() => {
    let cancelled = false;
    Promise.all(
      initialTabs.tabs.map((t) =>
        idbGet<KeptResult<SqlResults>>(tabResultsKey(t.id)).then((k) => ({ id: t.id, k })),
      ),
    ).then((loaded) => {
      if (cancelled) return;
      const byId = new Map(loaded.map((x) => [x.id, x.k]));
      // Each tab's kept result fills only that tab's slot, and only beside the query that is its
      // text now (the active tab's is the editor's) and while the tab has not run since: a run
      // since mount is newer than anything kept.
      const editorText = sqlTextRef.current;
      const editorTab = activeTabIdRef.current;
      setTabs((prev) =>
        prev.map((t) => {
          const k = byId.get(t.id);
          const r = ranTabs.current.has(t.id)
            ? null
            : restored(k, t.id === editorTab ? editorText : t.sqlText);
          if (!r || !k) return t;
          resultQueries.current.set(t.id, k.query);
          return {
            ...t,
            resultColumns: r.columns,
            resultRows: r.rows,
            resultError: r.error,
            resultPartial: r.partial ?? false,
            resultSample: r.sample ?? null,
            statements: r.statements,
            statementIndex: r.statementIndex,
          };
        }),
      );
    });
    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps -- intentional mount-only effect; idb hydration runs once, initialTabs captured at mount
  }, []);

  useEffect(() => {
    removeStored("provisa.sql.pending_query");
  }, []);

  // Persist tab metadata + per-tab sql/nl whenever the active tab's text changes.
  useEffect(() => {
    const merged = tabs.map((t) => (t.id === activeTabId ? { ...t, sqlText, nlText } : t));
    persistTabsMeta(merged, activeTabId);
  }, [tabs, activeTabId, sqlText, nlText]);

  const domainMap = useMemo(
    () => Object.fromEntries(domainsData.map((d) => [domainToSqlName(d.id), d])),
    [domainsData],
  );

  const sqlSchema = useMemo(() => {
    const schema: Record<string, string[] | Record<string, string[]>> = {};
    for (const t of tables) {
      const cols = t.columns.flatMap((c) =>
        c.nativeFilterType
          ? [c.computedSqlAlias, `_nf_${c.computedSqlAlias}`]
          : [c.computedSqlAlias],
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

  // REQ-2376 (amended 2026-12-23): what a statement names, of every domain the role reads.
  const narrows = useSelectionNarrows();
  const { names: model, error: modelError } = useModelNames(actingRoles, narrows);
  const relations = useMemo(
    (): SqlRelation[] => [
      // The system domains' own tables are no registered ones.
      ...(model?.rootFields ?? []).map((r) => ({
        schema: domainToSqlName(r.domainId),
        names: [r.tableName],
        domains: [r.domainId],
      })),
      ...tables.flatMap((tb) =>
        tb.domainId
          ? [
              {
                schema: domainToSqlName(tb.domainId),
                names: [tb.sqlName, tb.alias, tb.tableName].filter((n): n is string => !!n),
                domains: [tb.domainId],
              },
            ]
          : [],
      ),
      ...metrics.map((m) => ({ schema: "metrics", names: [m.name], domains: listingDomains(m) })),
    ],
    [tables, metrics, model],
  );
  const relationsRead = !tablesLoading && !metricsLoading && (!narrows || model !== null);
  const [handedSql, setHandedSql] = useState<{ sql: string; seq: number } | null>(null);
  useBringDomains(
    useMemo(
      () =>
        handedSql && {
          seq: handedSql.seq,
          names: relationsRead ? sqlNames(handedSql.sql, relations) : null,
        },
      [handedSql, relationsRead, relations],
    ),
  );
  const outside = useOutsideNames(
    useMemo(() => sqlNames(sqlText, relations), [sqlText, relations]),
  );

  const sqlLanguage = useMemo(() => sql({ dialect: PostgreSQL, schema: sqlSchema }), [sqlSchema]);
  const sqlExtensions = useMemo(
    () => [
      sqlLanguage,
      outsideDomainsMarks(outside, (n) =>
        t("queryDomains.outside", { names: n.text, domain: n.domains.join(", ") }),
      ),
    ],
    [sqlLanguage, outside, t],
  );

  const viewSqlExtensions = useMemo(
    () => [sql({ dialect: PostgreSQL }), EditorView.lineWrapping],
    [],
  );

  const viewSqlNormalized = useMemo(() => {
    const COMMENT_PREFIX = "-- provisa-params:";
    const PARAM_RE = /\$(\d+)=(NULL|TRUE|FALSE|-?\d+(?:\.\d+)?|'(?:[^']|'')*')/g;

    const lines = sqlText.trim().replace(/;+$/, "").split("\n");
    const params: Record<number, string> = {};
    let filtered = lines;
    for (let i = 0; i < lines.length; i++) {
      if (lines[i].trim().startsWith(COMMENT_PREFIX)) {
        for (const m of lines[i].matchAll(PARAM_RE)) params[parseInt(m[1])] = m[2];
        filtered = [...lines.slice(0, i), ...lines.slice(i + 1)];
        break;
      }
    }
    let sql = filtered.join("\n");
    if (Object.keys(params).length > 0) {
      sql = sql.replace(/\$(\d+)/g, (_, n) => params[parseInt(n)] ?? `$${n}`);
    }
    // Strip trailing LIMIT (and optional OFFSET) — views must not have a fixed limit
    return sql
      .replace(/\s+LIMIT\s+\d+(\s+OFFSET\s+\d+)?$/i, "")
      .replace(/\s+OFFSET\s+\d+\s+LIMIT\s+\d+$/i, "")
      .trim();
  }, [sqlText]);

  const viewHasParams = useMemo(() => /\$\d+/.test(viewSqlNormalized), [viewSqlNormalized]);

  // REQ-1322: the editor references the semantic metrics schema.
  const sqlReferencesMetrics = useMemo(() => /\bmetrics\.\w+/i.test(sqlText), [sqlText]);
  // REQ-1318: non-null when the view SQL is a pure semantic metric query.
  const metricViewInfo = useMemo(
    () => parseSemanticMetricQuery(viewSqlNormalized),
    [viewSqlNormalized],
  );

  // REQ-1322: the compiler-derived expansion, read off the same EXPLAIN gesture (REQ-1519) — the
  // server compiler is the single generator (REQ-1321). It is the SEMANTIC form: the plan's
  // physical SQL names source catalogs, which the pipeline refuses on the way back in, so it is
  // not something a user can preview and then run. The statement goes to the explain endpoint as
  // written: prefixing it with the word EXPLAIN and posting it to /data/sql parses as an opaque
  // command, so the metric expansion stage never runs and `metrics.<name>` reaches the engine as
  // a schema it does not have.
  const fetchExpansion = useCallback(async (): Promise<{ text: string; isError: boolean }> => {
    const inner = sqlText.trim().replace(/;+$/, "");
    try {
      const plan = await explainSql(inner, role, false);
      if (plan.semantic_sql === null) {
        return { text: t("sqlPage.expansionNoMetric"), isError: true };
      }
      return { text: plan.semantic_sql, isError: false };
    } catch (e) {
      return { text: e instanceof Error ? e.message : String(e), isError: true };
    }
  }, [sqlText, role, t]);

  const handleShowExpansion = useCallback(async () => {
    setExpansionOpen(true);
    setExpansionLoading(true);
    try {
      // fetchExpansion answers a failure as its text.
      const { text } = await fetchExpansion();
      setExpansionText(text);
    } finally {
      setExpansionLoading(false);
    }
  }, [fetchExpansion]);

  // REQ-1723: the same rule the SCHEMA tree filters by (below) has to filter the
  // Metrics/Facts/Dimensions groups above it too, or unchecking a domain hides its tables from one
  // panel while its facts, dimensions, and derived metrics keep showing in the other.
  const isDomainVisible = useCallback(
    (domainId: string) => {
      // meta and ops are listed in the Domains menu like any domain, so they filter like any domain.
      return checkedDomains.size === 0 || checkedDomains.has(domainId);
    },
    [checkedDomains],
  );

  const domainGroups = useMemo(() => {
    const groups: Record<string, ListedTable[]> = {};
    for (const t of tables) {
      if (t.domainId && !isDomainVisible(t.domainId)) continue;
      const d = t.domainId ? domainToSqlName(t.domainId) : "(no domain)";
      (groups[d] = groups[d] || []).push(t);
    }
    return groups;
  }, [tables, isDomainVisible]);

  // Facts/Dimensions read straight off the table list. REQ-1319 (amended 2026-12-04): a metric is
  // shown when any of its domains -- derived by the server from the tables it reads -- is visible.
  const domainFilteredTables = useMemo(
    () => tables.filter((t) => !t.domainId || isDomainVisible(t.domainId)),
    [tables, isDomainVisible],
  );
  const domainFilteredMetrics = useMemo(
    () =>
      metrics.filter((m) => {
        const domains = listingDomains(m); // REQ-2319: none for a public metric
        return domains.length === 0 || domains.some(isDomainVisible);
      }),
    [metrics, isDomainVisible],
  );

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
  // REQ-2433: a query from Polly's answer is put in at this editor's cursor, and not run.
  useEditorInsert("/sql", insertAtCursor);

  const toggleDomain = (d: string) =>
    setExpandedDomains((prev) => {
      const next = new Set(prev);
      if (next.has(d)) {
        next.delete(d);
        setDomainPages((p) => {
          const n = { ...p };
          delete n[d];
          return n;
        });
      } else {
        next.add(d);
      }
      return next;
    });

  const toggleTable = (t: string) =>
    setExpandedTables((prev) => {
      const next = new Set(prev);
      if (next.has(t)) next.delete(t);
      else next.add(t);
      return next;
    });

  const handleCopy = useCallback(() => {
    navigator.clipboard.writeText(sqlText).then(() => {
      setCopied(true);
      setTimeout(() => setCopied(false), 1500);
    });
  }, [sqlText]);

  // Client-side grid state (sort/filter/group/page/widths/export) — shared hook.
  const grid = useResultsGrid(resultRows, resultColumns, undefined, undefined, resultColumnTypes);
  const { resetGrid } = grid;

  // ----- Query tab actions -----
  const mergeActive = useCallback(
    (): SqlTab[] => tabs.map((t) => (t.id === activeTabId ? { ...t, sqlText, nlText } : t)),
    [tabs, activeTabId, sqlText, nlText],
  );

  const loadTabIntoWorkingState = useCallback(
    (t: SqlTab) => {
      setSqlText(t.sqlText);
      setNlText(t.nlText);
      setStopped(false);
      setQueryStats(null);
      setNlError("");
      resetGrid();
      setResultTab("results");
    },
    [resetGrid],
  );

  const switchTab = useCallback(
    (id: string) => {
      if (id === activeTabId) return;
      const merged = mergeActive();
      const target = merged.find((t) => t.id === id);
      if (!target) return;
      setTabs(merged);
      setActiveTabId(id);
      loadTabIntoWorkingState(target);
    },
    [activeTabId, mergeActive, loadTabIntoWorkingState],
  );

  const addTab = useCallback(() => {
    const merged = mergeActive();
    const tab = emptyTab(newTabId(), nextTabTitle(merged));
    setTabs([...merged, tab]);
    setActiveTabId(tab.id);
    loadTabIntoWorkingState(tab);
  }, [mergeActive, loadTabIntoWorkingState]);

  // A hand-off from another page or from Polly: open the SQL in a new tab (and run it when asked),
  // or offer to save a view of a table. Handled whether or not the page was already open.
  useNavPayload<{
    sql?: string;
    autoRun?: boolean;
    viewTable?: RegisteredTable;
    role?: string;
    params?: string[];
  }>((payload) => {
    if (payload.viewTable) setViewTable(payload.viewTable);
    // REQ-2083: a demo tour's step hands the next statement its bound values.
    if (payload.params != null) {
      setBoundParams(payload.params);
      return;
    }
    if (payload.role != null) {
      setHandedRole(payload.role);
      setRole(payload.role);
      return;
    }
    if (payload.sql == null) return;
    const merged = mergeActive();
    // Handed SQL is machine-written: it arrives formatted, in a fresh tab.
    let pretty = payload.sql;
    try {
      pretty = prettifySql(payload.sql);
    } catch {
      // By design, not a fallback (REQ-2433): SQL that does not parse (a statement from Polly's
      // answer with a placeholder in it) cannot be formatted, so it opens exactly as written and
      // the editor shows where it does not parse, as Prettify does.
    }
    const tab = emptyTab(newTabId(), nextTabTitle(merged), pretty);
    setTabs([...merged, tab]);
    setActiveTabId(tab.id);
    loadTabIntoWorkingState(tab);
    pendingAutoRunRef.current = payload.autoRun === true ? pretty : null;
    setHandedSql((prev) => ({ sql: pretty, seq: (prev?.seq ?? 0) + 1 }));
  });

  // REQ-1322: the server expansion severs the metric link permanently (no re-ingestion path), so it
  // opens as a NEW query rather than overwriting the one it came from: the metric-referencing SQL is
  // the only copy of what the author actually wrote, and detaching over it would destroy it to
  // produce something that can never be turned back. Because the original survives, there is nothing
  // to warn about and no confirmation step — the detach is just another query. The expansion arrives
  // as machine-written SQL, so it is prettified on the way into the editor.
  const handleDetach = useCallback(async () => {
    const { text, isError } = await fetchExpansion();
    if (isError) {
      updateTab(activeTabId, { resultError: text });
      return;
    }
    let pretty = text;
    try {
      pretty = prettifySql(text);
    } catch {
      /* leave the expansion unchanged if the formatter can't parse it */
    }
    const merged = mergeActive();
    const tab: SqlTab = {
      ...emptyTab(newTabId(), nextTabTitle(merged), pretty),
      detached: true,
    };
    setTabs([...merged, tab]);
    setActiveTabId(tab.id);
    loadTabIntoWorkingState(tab);
  }, [fetchExpansion, mergeActive, loadTabIntoWorkingState, updateTab, activeTabId]);

  const closeTab = useCallback(
    (id: string) => {
      const merged = mergeActive();
      if (merged.length <= 1) {
        // Never drop the last tab — reset it to blank instead.
        const blank = emptyTab(merged[0].id, merged[0].title);
        setTabs([blank]);
        setActiveTabId(blank.id);
        loadTabIntoWorkingState(blank);
        idbDel(tabResultsKey(blank.id));
        return;
      }
      const idx = merged.findIndex((t) => t.id === id);
      const remaining = merged.filter((t) => t.id !== id);
      removeStored(tabSqlKey(id));
      removeStored(tabNlKey(id));
      idbDel(tabResultsKey(id));
      if (id === activeTabId) {
        const next = remaining[Math.min(idx, remaining.length - 1)];
        setActiveTabId(next.id);
        loadTabIntoWorkingState(next);
      }
      setTabs(remaining);
    },
    [activeTabId, mergeActive, loadTabIntoWorkingState],
  );

  const renameTab = useCallback((id: string, title: string) => {
    setTabs((prev) => prev.map((t) => (t.id === id ? { ...t, title } : t)));
  }, []);

  const handleSaveView = useCallback(async () => {
    if (!viewId.trim() || !viewDomainId.trim()) return;
    setViewSaving(true);
    setViewMsg("");
    try {
      // REQ-1318: a metric view registers through the real viewMetrics input — the server
      // generates the view SQL from the spec and regenerates it when the metric changes.
      const asMetricView = metricViewInfo !== null && saveAsMetricView;
      const columns = viewColumns.map((c) => ({
        name: c.name,
        alias: c.alias || undefined,
        description: c.description || undefined,
        scope: c.scope,
        visibleTo: c.visibleTo,
        masks: c.masks,
      }));
      const input = {
        sourceId: DERIVED_SOURCE_ID,
        domainId: viewDomainId.trim(),
        schemaName: "views",
        tableName: viewId.trim(),
        ...(regionChoices.regions.length > 0 ? { region: viewRegion } : {}),
        alias: viewId.trim(),
        description: viewDescription.trim() || undefined,
        viewSql: asMetricView ? undefined : viewSqlNormalized,
        viewMetrics:
          asMetricView && metricViewInfo
            ? {
                metrics: [metricViewInfo.metric],
                dimensions: metricViewInfo.dimensions,
                filters: [],
              }
            : undefined,
        columns,
      };
      // REQ-2109 (settled): a view this editor may create is created on the Views page, in the same
      // sections as its editor, where every setting of it is set before one Save registers it.
      if (canCreateView) {
        const registration: Registration = {
          input,
          pagination: null,
          pagingKind: null,
          pagingCeilingRows: null,
          rowRules: [],
        };
        setViewModal(false);
        setViewColumns([]);
        navigate("/views", { state: { createView: registration } });
        return;
      }
      const result = await registerTable(input);
      const idMatch = result.message.match(/\(id=(\d+)\)/);
      const newTableId = idMatch ? parseInt(idMatch[1], 10) : null;
      setViewMsg(canCreateView ? "View created." : "View request submitted.");
      setSavedViewId(newTableId);
      // Reveal the view's domain in the filter so it shows in the schema sidebar / Views list
      // immediately (the created view is registered under viewDomainId).
      ensureDomainChecked(viewDomainId.trim());
      refetchTables();
      refetchRelationships();
      setStored("provisa.schema.version", String(Date.now()));
      window.dispatchEvent(new StorageEvent("storage", { key: "provisa.schema.version" }));
    } catch (e) {
      setViewMsg(`Error: ${e instanceof Error ? e.message : String(e)}`);
    } finally {
      setViewSaving(false);
    }
  }, [
    viewId,
    viewDescription,
    viewDomainId,
    viewSqlNormalized,
    metricViewInfo,
    saveAsMetricView,
    canCreateView,
    viewColumns,
    viewRegion,
    regionChoices.regions.length,
    registerTable,
    refetchTables,
    refetchRelationships,
    ensureDomainChecked,
    navigate,
  ]);

  // REQ-1519: describe the statement through the ONE pipeline instead of running it. The plan
  // comes back governed, optimized and routed, so the tree is the tree for the SQL that would run.
  const analyzeStatement = useCallback(
    async (statement: string) => {
      setAnalyzeChoices(null);
      setAnalyzing(true);
      setAnalyzeError("");
      try {
        const plan = await explainSql(statement, role, false);
        setAnalyzePlan(plan);
      } catch (e) {
        setAnalyzePlan(null);
        setAnalyzeError(e instanceof Error ? e.message : String(e));
      } finally {
        setAnalyzing(false);
      }
      setResultTab("analyze");
    },
    [role],
  );

  // Statements are split as the run splits them (the server's splitter: comment-only segments are
  // dropped, leading comments stay with the statement after them). Several: the reader picks one.
  const handleAnalyze = useCallback(async () => {
    if (!sqlText.trim()) return;
    let statements: string[];
    try {
      statements = await splitSql(sqlText);
    } catch (e) {
      setAnalyzePlan(null);
      setAnalyzeError(e instanceof Error ? e.message : String(e));
      setResultTab("analyze");
      return;
    }
    if (statements.length > 1) {
      setAnalyzeChoices(statements);
      return;
    }
    if (statements.length === 1) await analyzeStatement(statements[0]);
  }, [sqlText, analyzeStatement]);

  // One statement's result, of the batch's, into the result shown (grid, profile, export).
  // Written into the tab whose result it is (a run's own tab, though another may be active by now).
  const showStatement = useCallback(
    (tabId: string, list: StatementResult[], index: number, query: string) => {
      const r = list[index];
      updateTab(tabId, {
        statements: list,
        statementIndex: index,
        resultColumns: r.columns,
        resultColumnTypes: r.columnTypes,
        resultRows: r.rows,
        resultError: r.error,
        resultRedirect: r.redirect,
        resultPartial: r.partial,
        resultSample: r.sample,
      });
      if (tabId === activeTabIdRef.current) resetGrid();
      resultQueries.current.set(tabId, query);
      idbSet(
        tabResultsKey(tabId),
        kept<SqlResults>(query, {
          columns: r.columns,
          rows: r.rows,
          error: r.error,
          partial: r.partial,
          sample: r.sample,
          statements: list,
          statementIndex: index,
        }),
      );
    },
    [updateTab, resetGrid],
  );

  const handleRun = useCallback(async () => {
    // No statement in the editor (blank, or comments alone): said in the results, and nothing sent.
    if (hasNoStatement(sqlText, "sql")) {
      setNoQueryTab(activeTabId);
      setResultTab("results");
      return;
    }
    setNoQueryTab(null);
    const aliased = autoAliasConflicts(sqlText);
    if (aliased !== sqlText) setSqlText(aliased);
    // The run's results go to the tab that started it, whichever is active when they arrive.
    const tabId = activeTabId;
    ranTabs.current.add(tabId);
    const controller = new AbortController();
    runRef.current = controller;
    setStopped(false);
    setRunning(true);
    updateTab(tabId, { resultError: "", resultRedirect: null });
    const t0 = performance.now();
    let run: Awaited<ReturnType<typeof runSqlEach>>;
    // REQ-2430: the sample each statement is sent with, by its place in the batch.
    let samples: ReturnType<typeof sampleTaken>[] = [];
    try {
      // Each statement is sampled on its own, so the batch is split as the server splits it; the
      // server answers one result per statement (runSqlEach answers a failure as its error).
      const split = await splitSql(aliased, controller.signal);
      samples = split.map((s) => sampleTaken(s, sampleMode, sampleSize));
      const sent = split.map((s) => wrapSampledSql(s, sampleMode, sampleSize));
      run = await runSqlEach(
        joinStatements(sent),
        role,
        statsEnabled,
        boundParams,
        controller.signal,
      );
      setBoundParams([]);
    } catch (e) {
      // The split refused: said as the run's error.
      run = { answers: [], error: e instanceof Error ? e.message : String(e) };
    } finally {
      // Still this run's: it is over. A stopped run's flag was cleared by Stop, and a newer run's
      // is its own.
      if (runRef.current === controller) setRunning(false);
    }
    // Stopped: Stop has said so, and what the aborted request answered (its abort) is not shown.
    if (runRef.current !== controller) return;
    runRef.current = null;
    const durationMs = Math.round(performance.now() - t0);
    updateTab(tabId, { execMs: durationMs });
    setQueryStats(run.provisa_stats ?? null);
    // The server answers one result per statement sent, in order.
    const results = run.answers.map((a, i) => toStatementResult(a, samples[i]));
    if (results.length > 0) showStatement(tabId, results, 0, aliased);
    else {
      // Refused as a whole, or a batch of no statements (comments alone).
      updateTab(tabId, {
        statements: [],
        statementIndex: 0,
        resultError: run.error ?? "",
        resultColumns: [],
        resultColumnTypes: NO_COLUMN_TYPES,
        resultRows: [],
        resultPartial: false,
        resultSample: null,
      });
      if (tabId === activeTabIdRef.current) resetGrid();
      resultQueries.current.set(tabId, aliased);
      idbSet(
        tabResultsKey(tabId),
        kept<SqlResults>(aliased, { columns: [], rows: [], error: run.error ?? "" }),
      );
    }
    setResultTab("results");
    const failed = run.error ?? results.find((r) => r.error)?.error ?? "";
    const entry = {
      sql: aliased.trim(),
      role,
      executedAt: Date.now(),
      durationMs,
      rowCount: results.reduce((n, r) => n + r.rows.length, 0),
      error: failed,
    };
    setHistory((prev) => {
      const next = [entry, ...prev.filter((h) => h.sql !== entry.sql || h.role !== entry.role)];
      saveHistory(next);
      return next;
    });
  }, [
    sqlText,
    role,
    sampleMode,
    sampleSize,
    activeTabId,
    statsEnabled,
    resetGrid,
    boundParams,
    showStatement,
    updateTab,
  ]);

  // Stop the run still out: its request is aborted, and the results say it was stopped.
  const handleStop = useCallback(() => {
    const controller = runRef.current;
    if (!controller) return;
    runRef.current = null;
    controller.abort();
    setRunning(false);
    setStopped(true);
    setResultTab("results");
  }, []);

  useEffect(() => {
    // The handed statement, once it is the editor's: on a page the hand-off opened, this runs in
    // the same commit as the hand-off, still holding the text of the tab that was active.
    if (pendingAutoRunRef.current !== null && sqlText === pendingAutoRunRef.current) {
      pendingAutoRunRef.current = null;
      // REQ-1359: "Open in SQL" opens the prettified SQL, then executes it.
      handleRun();
    }
  }, [sqlText, handleRun]);

  const handleOpenViewModal = useCallback(() => {
    setViewId("");
    setViewDescription("");
    setViewDomainId("");
    setViewMsg("");
    setSaveAsMetricView(true); // REQ-1318: default on
    // Build a lookup of column descriptions from all registered tables.
    // Build description lookup keyed by both raw column name and tableName_columnName
    // so aliased result columns like "users_id" still find "id"'s description.
    const colDescMap = new Map<string, string>();
    for (const t of tables) {
      for (const c of t.columns) {
        if (c.description) {
          if (!colDescMap.has(c.columnName)) colDescMap.set(c.columnName, c.description);
          const aliased = `${t.tableName}_${c.columnName}`;
          if (!colDescMap.has(aliased)) colDescMap.set(aliased, c.description);
        }
      }
    }
    setViewColumns(
      resultColumns.map((name) => ({
        name,
        alias: "",
        description: colDescMap.get(name) ?? "",
        scope: "domain" as const,
        visibleTo: roles,
        masks: [],
      })),
    );
    setViewOpenings((n) => n + 1);
    setViewModal(true);
  }, [tables, resultColumns, roles]);

  const handleCloseConfirmation = useCallback(() => {
    setViewMsg("");
    setViewId("");
    setViewDescription("");
    setViewDomainId("");
  }, []);

  return (
    <ExploreShell
      testId="sql-page"
      toolbar={
        <Group justify="space-between" wrap="nowrap" style={{ flex: 1, minWidth: 0 }}>
          <Group gap="0.75rem" wrap="nowrap">
            <Text fw={600} size="0.9rem" style={{ letterSpacing: "0.02em" }}>
              {t("sqlPage.title")}
            </Text>
            <SegmentedControl
              size="xs"
              value={topTab}
              onChange={(v) => setTopTab(v as TopTab)}
              data={[
                { label: t("sqlPage.tabSql"), value: "sql" },
                { label: t("sqlPage.tabCanvas"), value: "canvas" },
              ]}
              data-testid="sql-page-top-tabs"
            />
          </Group>
          <Group gap="0.75rem" wrap="nowrap" ml="auto">
            {sqlReferencesMetrics && (
              <>
                <Button
                  size="compact-xs"
                  variant="default"
                  onClick={handleShowExpansion}
                  data-testid="sql-show-expansion"
                >
                  {t("sqlPage.showExpansion")}
                </Button>
                <Button
                  size="compact-xs"
                  color="orange"
                  variant="light"
                  onClick={handleDetach}
                  data-testid="sql-detach"
                >
                  {t("sqlPage.detachToSemantic")}
                </Button>
              </>
            )}
            {execMs !== null && (
              <Text size="0.75rem" c="var(--text-muted)">
                {t("sqlPage.execMs", { ms: execMs })}
              </Text>
            )}
            <Checkbox
              size="xs"
              label={t("sqlPage.queryStats")}
              checked={statsEnabled}
              onChange={(e) => {
                setStatsEnabled(e.currentTarget.checked);
                setStored("sql:statsEnabled", String(e.currentTarget.checked));
              }}
              data-testid="sql-page-stats-checkbox"
            />
          </Group>
        </Group>
      }
    >
      {/* Schema browser drawer */}
      <SchemaBrowser
        sidebarOpen={sidebarOpen}
        setSidebarOpen={setSidebarOpen}
        domainGroups={domainGroups}
        domainMap={domainMap}
        expandedDomains={expandedDomains}
        expandedTables={expandedTables}
        domainPages={domainPages}
        topTab={topTab}
        insertAtCursor={insertAtCursor}
        toggleDomain={toggleDomain}
        toggleTable={toggleTable}
        setDomainPages={setDomainPages}
        metrics={domainFilteredMetrics}
        tables={domainFilteredTables}
      />

      {/* Right pane */}
      <ExploreMain>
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
            metrics={metrics}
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
            overflow: "hidden",
            flexDirection: "column",
          }}
        >
          <ExploreStack
            storageKey="provisa.sql.editorHeight"
            initial={380}
            min={200}
            testId="sql-stack"
            editor={
              <SqlEditorPanel
                tabs={tabs}
                activeTabId={activeTabId}
                switchTab={switchTab}
                addTab={addTab}
                closeTab={closeTab}
                renameTab={renameTab}
                nlText={nlText}
                setNlText={setNlText}
                nlLoading={nlLoading}
                setNlLoading={setNlLoading}
                nlError={nlError}
                setNlError={setNlError}
                setSqlText={setSqlText}
                role={role}
                sqlText={sqlText}
                sqlExtensions={sqlExtensions}
                outside={outside}
                outsideError={modelError}
                editorViewRef={editorViewRef}
                copied={copied}
                handleCopy={handleCopy}
                running={running}
                handleRun={handleRun}
                handleStop={handleStop}
                handleAnalyze={handleAnalyze}
                analyzeChoices={analyzeChoices}
                chooseAnalyze={analyzeStatement}
                dismissAnalyzeChoices={() => setAnalyzeChoices(null)}
                analyzing={analyzing}
                sampleMode={sampleMode}
                setSampleMode={setSampleMode}
                sampleSize={sampleSize}
                setSampleSize={setSampleSize}
                roles={roleOptions}
                allRoles={allRolesValue.includes(",") ? allRolesValue : null}
                setRole={setRole}
                asOf={asOf}
                setAsOf={(v) => {
                  setAsOf(v);
                  setSqlText((text) => withTimeTravel(text, tables, { asOf: v, asRecorded }));
                }}
                asRecorded={asRecorded}
                setAsRecorded={(v) => {
                  setAsRecorded(v);
                  setSqlText((text) => withTimeTravel(text, tables, { asOf, asRecorded: v }));
                }}
                timesOffered={timesOffered(sqlText, tables)}
                boundParams={boundParams}
                viewTable={viewTable}
                viewSaving={viewSaving}
                setViewSaving={setViewSaving}
                updateTable={updateTable}
                onViewSaved={(version) => setViewTable((v) => v && { ...v, version })}
                canCreateView={canCreateView}
                canRequestView={canRequestView}
                onOpenViewModal={handleOpenViewModal}
              />
            }
            results={
              <ResultsPanel
                resultTab={resultTab}
                setResultTab={setResultTab}
                running={running}
                stopped={stopped}
                resultError={resultError}
                noQuery={noQueryTab === activeTabId}
                resultRedirect={resultRedirect}
                resultRows={resultRows}
                resultColumns={resultColumns}
                rowsPartial={resultPartial}
                rowsSample={resultSample}
                answered={execMs !== null}
                statements={statements}
                statementIndex={statementIndex}
                // A batch's statements are held only after a run or a restore, each of which keeps
                // the tab's query.
                onStatement={(i) =>
                  showStatement(activeTabId, statements, i, resultQueries.current.get(activeTabId)!)
                }
                grid={grid}
                errors={errors}
                history={history}
                queryStats={queryStats}
                analyzePlan={analyzePlan}
                analyzeError={analyzeError}
                sqlText={sqlText}
                setSqlText={setSqlText}
                setRole={setRole}
              />
            }
          />
        </div>
      </ExploreMain>

      {/* REQ-1322: read-only server expansion of the metric query */}
      <Drawer
        opened={expansionOpen}
        onClose={() => setExpansionOpen(false)}
        position="right"
        size="lg"
        title={<Title order={4}>{t("sqlPage.expansionTitle")}</Title>}
        data-testid="sql-expansion-drawer"
      >
        {expansionLoading ? (
          <Text size="sm" c="var(--text-muted)">
            {t("sqlPage.expansionLoading")}
          </Text>
        ) : (
          <pre
            data-testid="sql-expansion-text"
            style={{
              whiteSpace: "pre-wrap",
              fontSize: "0.75rem",
              fontFamily: "monospace",
              margin: 0,
            }}
          >
            {expansionText}
          </pre>
        )}
      </Drawer>

      <ViewModal
        viewModal={viewModal}
        setViewModal={setViewModal}
        viewMsg={viewMsg}
        canCreateView={canCreateView}
        handleSaveView={handleSaveView}
        viewSaving={viewSaving}
        viewId={viewId}
        setViewId={setViewId}
        viewDomainId={viewDomainId}
        setViewDomainId={setViewDomainId}
        viewHasParams={viewHasParams}
        viewDescription={viewDescription}
        setViewDescription={setViewDescription}
        viewRegion={viewRegion}
        setViewRegion={setViewRegion}
        regions={regionChoices.regions}
        viewSqlNormalized={viewSqlNormalized}
        viewSqlExtensions={viewSqlExtensions}
        domainMap={domainMap}
        metricViewInfo={metricViewInfo}
        saveAsMetricView={saveAsMetricView}
        setSaveAsMetricView={setSaveAsMetricView}
        savedViewId={savedViewId}
        setSavedViewId={setSavedViewId}
        setViewColumns={setViewColumns}
        onNavigateToViews={() => navigate("/views")}
        onCloseConfirmation={handleCloseConfirmation}
      />
    </ExploreShell>
  );
}
