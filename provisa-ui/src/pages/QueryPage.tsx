// Copyright (c) 2026 Kenneth Stott
// Canary: b7c1ef87-ea60-414e-9f67-8122db7579e4
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { hasNoStatement } from "../lib/noStatement";
import { useRef, useCallback, useState, useMemo, useEffect, type RefObject } from "react";
import { useNavPayload } from "../hooks/useNavPayload";
import { useTranslation } from "react-i18next";
import {
  ActionIcon,
  Alert,
  Checkbox,
  Group,
  NumberInput,
  Text,
  useMantineColorScheme,
} from "@mantine/core";
import { Select } from "../components/Select";
import { X } from "lucide-react";
import * as monaco from "monaco-editor";
import { GraphiQL } from "graphiql";
import { createGraphiQLFetcher, type Fetcher } from "@graphiql/toolkit";
import { parse, getOperationAST, buildClientSchema, type GraphQLSchema } from "graphql";
import "@graphiql/react/style.css";
import "@graphiql/plugin-explorer/style.css";
import "@graphiql/plugin-doc-explorer/style.css";
import "graphiql/graphiql.css";
import "./QueryPage.css";
import { ExploreShell } from "../components/explore/ExploreShell";
import { useAuth } from "../context/AuthContext";
import { useDomainFilter } from "../context/DomainFilterContext";
import { provisaToolsPlugin } from "../plugins/provisa-tools";
import { ResponseTableOverlay } from "../plugins/table-view";
import {
  serverTimingsOf,
  setLastQueryTiming,
  subscribeQueryTiming,
  type QueryTiming,
} from "../query-timing";
import { RunTimings } from "../components/QueryTimings";
import { noteRun } from "../plugins/graphqlResponseStore";
import { prewarmEngine } from "../lib/engineWake";
import { HeadersQuickInsert } from "../plugins/headers-quick-insert";
import {
  useGraphiQL,
  useGraphiQLActions,
  useOperationsEditorState,
  useOptimisticState,
} from "@graphiql/react";

// @ts-expect-error -- CJS fork, no type declarations
import { Explorer } from "graphiql-explorer";
import { explorerDefaultArgValue } from "./explorerArgDefaults";
import { useDomains } from "../hooks/useAdminQueries";
import { serverMessage } from "../i18n/serverMessage";
import { domainAliasMap, SYSTEM_SCHEMA_GQL_PREFIX } from "../types/admin";
import { localizedStreamFrame } from "./streamErrors";
import { getStored, scopedStorage, setStored, storageKey } from "../lib/browserStorage";
import { useNamedDemo } from "../context/NamedDemoContext";
import { OpenFromNav } from "./graphiqlOpenFromNav";
import { savedActiveTab } from "./graphiqlSavedTab";
import { editorTypeOptions } from "./graphiqlEditorType";
import { useScreenEditor } from "../mcp/screenState";
import { StopButton } from "../components/StopButton";

// REQ-2277: every GraphiQL editor is given the query editors' type as it is created.
monaco.editor.onDidCreateEditor((created) =>
  created.updateOptions(editorTypeOptions(document.documentElement)),
);

/** Register # @provisa hint completions in the GraphQL Monaco editor. */
monaco.languages.registerCompletionItemProvider("graphql", {
  triggerCharacters: ["#", "@", " ", "="],
  provideCompletionItems(model, position) {
    const lineText = model.getValueInRange({
      startLineNumber: position.lineNumber,
      startColumn: 1,
      endLineNumber: position.lineNumber,
      endColumn: position.column,
    });

    const trimmed = lineText.trimStart();

    // Non-comment lines: suggest Provisa operation-level directives on "@"
    if (!trimmed.startsWith("#")) {
      const atMatch = lineText.match(/@(\w*)$/);
      if (!atMatch) return { suggestions: [] };
      const typed = atMatch[1];
      const atStart = position.column - typed.length - 1; // column of "@"
      const mkRangeAt = (startCol: number) => ({
        startLineNumber: position.lineNumber,
        endLineNumber: position.lineNumber,
        startColumn: startCol,
        endColumn: position.column,
      });
      const directives = [
        {
          label: "@cached",
          insertText: "cached(ttl: ${1:300})",
          detail: "Cache results for N seconds",
          documentation:
            "Cache this query's results server-side. ttl is the time-to-live in seconds (0 = disable).",
        },
        {
          label: "@route",
          insertText: "route(engine: ${1|FEDERATED,DIRECT|})",
          detail: "Force execution engine",
          documentation: "FEDERATED = federated execution, DIRECT = native driver.",
        },
        {
          label: "@join",
          insertText: "join(strategy: ${1|BROADCAST,PARTITIONED|})",
          detail: "Federated join strategy",
          documentation: "BROADCAST: small dimension table. PARTITIONED: large fact-to-fact join.",
        },
        {
          label: "@reorder",
          insertText: "reorder(enabled: ${1|false,true|})",
          detail: "Federated join reordering",
          documentation:
            "enabled: false disables the federation engine's cost-based join reordering.",
        },
        {
          label: "@broadcastSize",
          insertText: 'broadcastSize(size: "${1:512MB}")',
          detail: "Max broadcast table size",
          documentation:
            "Sets the federation engine join_max_broadcast_table_size session property.",
        },
        {
          label: "@redirect",
          insertText:
            'redirect(format: "${1|parquet,csv,arrow,ndjson,json|}", threshold: ${2:10000})',
          detail: "Redirect large results to object store",
          documentation: "Streams results to MinIO/S3 when row count exceeds threshold.",
        },
        {
          label: "@sink",
          insertText: 'sink(topic: "${1:topic-name}")',
          detail: "Stream results to Kafka topic",
          documentation: "Publishes query results to the specified Kafka topic.",
        },
        {
          label: "@watermark",
          insertText: "watermark",
          detail: "Mark watermark field (field-level)",
          documentation:
            "Applied to a field to mark it as the watermark/cursor column for incremental queries.",
        },
      ];
      return {
        suggestions: directives
          .filter((d) => d.label.slice(1).startsWith(typed))
          .map((d) => ({
            label: d.label,
            kind: monaco.languages.CompletionItemKind.Keyword,
            detail: d.detail,
            documentation: d.documentation,
            insertText: d.insertText,
            insertTextRules: monaco.languages.CompletionItemInsertTextRule.InsertAsSnippet,
            range: mkRangeAt(atStart),
          })),
      };
    }

    const commentContent = trimmed.slice(1).trimStart();

    const mkRange = (startCol: number) => ({
      startLineNumber: position.lineNumber,
      endLineNumber: position.lineNumber,
      startColumn: startCol,
      endColumn: position.column,
    });

    // After "# @provisa " → suggest commands
    const provisaMatch = commentContent.match(/^@provisa\s+(\S*)$/);
    if (provisaMatch) {
      const typed = provisaMatch[1];
      const cmdStart = position.column - typed.length;
      return {
        suggestions: [
          {
            label: "route=federated",
            kind: monaco.languages.CompletionItemKind.EnumMember,
            detail: "Force federated execution",
            documentation:
              "Route this query through the federation engine even if a direct driver is available.",
            insertText: "route=federated",
            range: mkRange(cmdStart),
          },
          {
            label: "route=direct",
            kind: monaco.languages.CompletionItemKind.EnumMember,
            detail: "Force direct driver",
            documentation:
              "Route this query directly to the source, bypassing federation. Only applies to single-source queries with a native driver.",
            insertText: "route=direct",
            range: mkRange(cmdStart),
          },
          {
            label: "join=broadcast",
            kind: monaco.languages.CompletionItemKind.EnumMember,
            detail: "Broadcast join strategy",
            documentation:
              "Sets federated engine join_distribution_type=BROADCAST. Broadcasts the smaller table to all nodes — best for small dimension tables.",
            insertText: "join=broadcast",
            range: mkRange(cmdStart),
          },
          {
            label: "join=partitioned",
            kind: monaco.languages.CompletionItemKind.EnumMember,
            detail: "Partitioned join strategy",
            documentation:
              "Sets federated engine join_distribution_type=PARTITIONED. Hash-partitions both sides — best for large fact-to-fact joins.",
            insertText: "join=partitioned",
            range: mkRange(cmdStart),
          },
          {
            label: "reorder=off",
            kind: monaco.languages.CompletionItemKind.EnumMember,
            detail: "Disable join reordering",
            documentation:
              "Sets federated engine join_reordering_strategy=NONE. Use when the federation engine's cost-based reordering produces a bad plan.",
            insertText: "reorder=off",
            range: mkRange(cmdStart),
          },
          {
            label: "broadcast_size=",
            kind: monaco.languages.CompletionItemKind.EnumMember,
            detail: "Max broadcast table size",
            documentation:
              "Sets federated engine join_max_broadcast_table_size. E.g. broadcast_size=512MB.",
            insertText: "broadcast_size=",
            range: mkRange(cmdStart),
          },
        ],
      };
    }

    // After "# " or "# @<partial>" → suggest @provisa
    const atMatch = commentContent.match(/^(@\S*)$/);
    if (atMatch || commentContent === "" || /^\S*$/.test(commentContent)) {
      const typed = atMatch ? atMatch[1] : commentContent;
      const typedStart = position.column - typed.length;
      return {
        suggestions: [
          {
            label: "@provisa",
            kind: monaco.languages.CompletionItemKind.Keyword,
            detail: "Provisa query hint",
            documentation: "Add a Provisa execution hint, e.g. route=federated or route=direct.",
            insertText: "@provisa ",
            range: mkRange(typedStart),
            command: { id: "editor.action.triggerSuggest", title: "Trigger suggest" },
          },
        ],
      };
    }

    return { suggestions: [] };
  },
});

const colors = {
  keyword: "hsl(var(--color-primary))",
  def: "hsl(var(--color-tertiary))",
  property: "hsl(var(--color-info))",
  qualifier: "hsl(var(--color-secondary))",
  attribute: "hsl(var(--color-tertiary))",
  number: "hsl(var(--color-success))",
  string: "hsl(var(--color-warning))",
  builtin: "hsl(var(--color-success))",
  string2: "hsl(var(--color-secondary))",
  variable: "hsl(var(--color-secondary))",
  atom: "hsl(var(--color-tertiary))",
};

const arrowOpen = (
  <svg
    width={5}
    height={8}
    viewBox="0 0 5 8"
    fill="currentColor"
    style={{ width: "var(--px-16)", transform: "rotate(90deg)" }}
  >
    <path d="M0 0L5 4L0 8Z" />
  </svg>
);
const arrowClosed = (
  <svg width={5} height={8} viewBox="0 0 5 8" fill="currentColor" style={{ width: "var(--px-16)" }}>
    <path d="M0 0L5 4L0 8Z" />
  </svg>
);
const checkboxUnchecked = (
  <svg
    width={15}
    height={15}
    viewBox="0 0 15 15"
    stroke="currentColor"
    fill="none"
    style={{ marginInlineEnd: "var(--px-4)" }}
  >
    <rect x="1.5" y="1.5" width="12" height="12" rx="1.5" strokeWidth="1.5" />
  </svg>
);
const checkboxChecked = (
  <svg
    width={15}
    height={15}
    viewBox="0 0 15 15"
    fill="currentColor"
    style={{ fill: "hsl(var(--color-info))", marginInlineEnd: "var(--px-4)" }}
  >
    <rect x="1.5" y="1.5" width="12" height="12" rx="1.5" />
    <path
      d="M4.5 7.5L6.5 9.5L10.5 5.5"
      stroke="white"
      strokeWidth="1.5"
      fill="none"
      strokeLinecap="round"
      strokeLinejoin="round"
    />
  </svg>
);

const explorerStyles = {
  buttonStyle: { cursor: "pointer", fontSize: "2em", lineHeight: 0 },
  explorerActionsStyle: { paddingTop: "var(--px-16)" },
  actionButtonStyle: {},
};

/** Custom ExplorerPlugin that syncs GraphiQL state with the Explorer. */
export function SyncedExplorerContent() {
  const { setOperationName, run } = useGraphiQLActions();
  const schema = useGraphiQL((s) => s.schema);
  const activeTabIndex = useGraphiQL((s) => s.activeTabIndex);
  const { domains } = useDomains();
  const domainLabels = useMemo(() => {
    const map: Record<string, string> = {};
    for (const [id, alias] of Object.entries(domainAliasMap(domains))) if (alias) map[alias] = id;
    return map;
  }, [domains]);
  // Canonical per-tab query from the store — reliable during tab switches
  const tabQuery = useGraphiQL((s) => s.tabs[s.activeTabIndex]?.query ?? "");
  const [liveQuery, setQuery] = useOptimisticState(useOperationsEditorState());
  // During a tab switch, liveQuery is still synced to the previous tab's editor.
  // Use tabQuery as the source of truth on the first render after a switch.
  const prevTabIndexRef = useRef(activeTabIndex);
  /* eslint-disable-next-line react-hooks/refs --
     sanctioned React render-phase pattern for detecting a prop change (activeTabIndex) to pick the source-of-truth query; the ref is read and updated in the same render with no side effects */
  const isTabSwitching = prevTabIndexRef.current !== activeTabIndex;
  /* eslint-disable-next-line react-hooks/refs --
     updating the previous-value ref during render is part of the same sanctioned prop-change detection pattern */
  if (isTabSwitching) prevTabIndexRef.current = activeTabIndex;
  const query = isTabSwitching ? tabQuery : liveQuery || tabQuery;

  const handleRunOperation = useCallback(
    (operationName?: string) => {
      if (operationName) setOperationName(operationName);
      run();
    },
    [run, setOperationName],
  );

  return (
    <Explorer
      key={activeTabIndex}
      schema={schema}
      query={query}
      onEdit={setQuery}
      onRunOperation={handleRunOperation}
      explorerIsOpen={true}
      colors={colors}
      arrowOpen={arrowOpen}
      arrowClosed={arrowClosed}
      checkboxUnchecked={checkboxUnchecked}
      checkboxChecked={checkboxChecked}
      styles={explorerStyles}
      title=""
      domainLabels={domainLabels}
      systemSchemaPrefixes={SYSTEM_SCHEMA_GQL_PREFIX}
      getDefaultScalarArgValue={explorerDefaultArgValue}
    />
  );
}

const syncedExplorerPlugin = {
  title: "GraphiQL Explorer",
  icon: () => (
    <svg height="1em" strokeWidth={1.5} viewBox="0 0 24 24" stroke="currentColor" fill="none">
      <path d="M18 6H20M22 6H20M20 6V4M20 6V8" strokeLinecap="round" strokeLinejoin="round" />
      <path d="M21.4 20H2.6C2.26863 20 2 19.7314 2 19.4V11H21.4C21.7314 11 22 11.2686 22 11.6V19.4C22 19.7314 21.7314 20 21.4 20Z" />
      <path
        d="M2 11V4.6C2 4.26863 2.26863 4 2.6 4H8.77805C8.92127 4 9.05977 4.05124 9.16852 4.14445L12.3315 6.85555C12.4402 6.94876 12.5787 7 12.722 7H14"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
    </svg>
  ),
  content: () => <SyncedExplorerContent />,
};

const REDIRECT_FORMAT_OPTIONS = [
  { value: "", labelKey: "queryPage.formatNone", mime: "" },
  { value: "parquet", labelKey: "queryPage.formatParquet", mime: "application/vnd.apache.parquet" },
  {
    value: "arrow",
    labelKey: "queryPage.formatArrow",
    mime: "application/vnd.apache.arrow.stream",
  },
  { value: "csv", labelKey: "queryPage.formatCsv", mime: "text/csv" },
  { value: "ndjson", labelKey: "queryPage.formatNdjson", mime: "application/x-ndjson" },
  { value: "json", labelKey: "queryPage.formatJson", mime: "application/json" },
] as const;

interface RedirectInfo {
  url: string;
  row_count: number;
  expires_in: number;
  content_type: string;
  // Present when the result was stored on the local disk fallback (object store unreachable) —
  // explains where it went and how to configure shared object storage.
  note?: string;
}

interface RedirectSettings {
  format: string;
  threshold: string;
  statsEnabled: boolean;
  onRedirect: (result: RedirectInfo | null) => void;
}

/** The reason a request is aborted when the viewer stops it, told apart from its timeout's. */
const STOPPED = new DOMException("The query was stopped", "AbortError");

/** ``answers``, whose return() -- GraphiQL's stop: its Stop, a run while one is out, or leaving the
 *  tab -- aborts the request at once. An async generator's own return() waits for the generator's
 *  pending step, which here is the request itself, so its answer would still be shown. */
function stoppable<T>(
  answers: AsyncGenerator<T>,
  controller: AbortController,
): AsyncIterableIterator<T> {
  return {
    [Symbol.asyncIterator]() {
      return this;
    },
    next: () => answers.next(),
    return: (value?: unknown) => {
      controller.abort(STOPPED);
      return answers.return(value as T);
    },
  };
}

function createProvisaFetch(settingsRef: React.RefObject<RedirectSettings>): (
  input: RequestInfo | URL,
  init: RequestInit | undefined,
  // Aborts the request: at the timeout, or when the viewer stops it.
  controller: AbortController,
) => Promise<Response> {
  return async (input, init, controller) => {
    const settings = settingsRef.current;
    settings.onRedirect(null);
    const headers = new Headers(init?.headers);
    headers.set("Accept", "application/json");
    if (settings.format) {
      headers.set("X-Provisa-Redirect-Format", settings.format);
      if (settings.threshold === "all") {
        headers.set("X-Provisa-Redirect", "true");
      } else if (settings.threshold) {
        headers.set("X-Provisa-Redirect-Threshold", settings.threshold);
      }
    }
    if (settings.statsEnabled) {
      headers.set("X-Provisa-Stats", "true");
    }

    const timeoutId = setTimeout(() => controller.abort(), 60000);
    let res: Response;
    const _t0 = performance.now();
    try {
      res = await fetch(input, { ...init, headers, signal: controller.signal });
    } finally {
      clearTimeout(timeoutId);
    }
    const contentType = res.headers.get("content-type") ?? "";

    if (contentType.includes("application/json")) {
      const body = await res.json();
      // REQ-2441: the round trip ends with the whole answer read; the server's own phases come
      // with every document it answers. An error it raised (not ok) carries none.
      setLastQueryTiming({
        roundTripMs: performance.now() - _t0,
        server: res.ok ? serverTimingsOf(body) : null,
      });
      // Single-field redirect
      if (body.redirect) {
        settings.onRedirect({
          url: body.redirect.redirect_url,
          row_count: body.redirect.row_count,
          expires_in: body.redirect.expires_in,
          content_type: body.redirect.content_type,
          note: body.redirect.note,
        });
        const synthetic = {
          data: {
            ...body.data,
            __redirect: {
              url: body.redirect.redirect_url,
              row_count: body.redirect.row_count,
              expires_in: body.redirect.expires_in,
              content_type: body.redirect.content_type,
            },
          },
        };
        return new Response(JSON.stringify(synthetic), {
          status: 200,
          headers: { "content-type": "application/json" },
        });
      }
      // Multi-field redirects (some or all fields redirected)
      if (body.redirects) {
        const redirectEntries = Object.entries(
          body.redirects as Record<
            string,
            {
              redirect_url: string;
              row_count: number;
              expires_in: number;
              content_type: string;
            }
          >,
        );
        const redirectData: Record<string, unknown> = {};
        for (const [field, info] of redirectEntries) {
          redirectData[`__redirect_${field}`] = {
            field,
            url: info.redirect_url,
            row_count: info.row_count,
            expires_in: info.expires_in,
            content_type: info.content_type,
          };
        }
        const synthetic = {
          data: {
            ...body.data,
            ...redirectData,
          },
        };
        return new Response(JSON.stringify(synthetic), {
          status: 200,
          headers: { "content-type": "application/json" },
        });
      }
      return new Response(JSON.stringify(body), {
        status: res.status,
        headers: { "content-type": "application/json" },
      });
    }

    const body = await res.text();
    setLastQueryTiming({ roundTripMs: performance.now() - _t0, server: null });
    return new Response(
      JSON.stringify({
        errors: [{ message: body || `HTTP ${res.status}` }],
      }),
      { status: 200, headers: { "content-type": "application/json" } },
    );
  };
}

/** REQ-2115: Polly's read_screen reads the operation in the editor and the open tab from here. */
function PublishToScreen() {
  // The store's tab, which the editor writes its operations into as they are typed. A tab whose
  // editor was never written holds no query: its editor is empty.
  const tab = useGraphiQL((s) => s.tabs[s.activeTabIndex]);
  useScreenEditor("/query", { language: "graphql", text: tab.query ?? "", tab: tab.title });
  return null;
}

/** While a query runs, Stop, where GraphiQL's run button is (hidden meanwhile, QueryPage.css): it
 *  aborts the request, and the response says the query was stopped. Icon-only: GraphiQL's toolbar
 *  is one icon wide, and a labelled Stop reached over the editor's corner. */
function StopQuery() {
  const { t } = useTranslation();
  const running = useGraphiQL((s) => s.isFetching || Boolean(s.subscription));
  const responseEditor = useGraphiQL((s) => s.responseEditor);
  const { stop, updateActiveTabValues } = useGraphiQLActions();
  if (!running) return null;
  return (
    <div className="graphiql-stop-slot">
      <StopButton
        onClick={() => {
          stop();
          const said = t("common.stopped");
          responseEditor?.setValue(said);
          updateActiveTabValues({ response: said });
        }}
        tip={t("common.stopQuery")}
        testId="graphql-stop"
        iconOnly
      />
    </div>
  );
}

/** Where a run with no statement in the editor says so: the response pane, as Stop says "Stopped"
 *  there. The fetcher (which sends nothing for such a run) calls what is set here. */
function NoQueryResponse({ saidRef }: { saidRef: RefObject<(() => void) | null> }) {
  const { t } = useTranslation();
  const responseEditor = useGraphiQL((s) => s.responseEditor);
  const { updateActiveTabValues } = useGraphiQLActions();
  useEffect(() => {
    saidRef.current = () => {
      const text = t("common.noQuery");
      responseEditor?.setValue(text);
      updateActiveTabValues({ response: text });
    };
    return () => {
      saidRef.current = null;
    };
  }, [saidRef, responseEditor, updateActiveTabValues, t]);
  return null;
}

/**
 * The introspected schema of each role set and domain set, for this page load, keyed as browser
 * storage would key it (per control plane and org). Kept in memory, never in browser storage: one
 * org's schema for many roles and domains is larger than the storage quota.
 */
const introspectedSchemas = new Map<string, GraphQLSchema>();

/** Query development page — embeds GraphiQL with Explorer (REQ-062). */
export function QueryPage() {
  // REQ-2008: GraphiQL's tabs, history and headers are saved in this control plane's and org's
  // scope; the page mounts again when it changes, so each scope opens its own tabs.
  const [graphiqlStorage] = useState(() => scopedStorage("graphiql:"));
  // REQ-2009: a named demo's example queries are the explorer's first tabs. GraphiQL opens them
  // only while the scope has no tabs saved, so the first time a demo is opened, not after.
  const { exampleQueries } = useNamedDemo();
  const [defaultTabs] = useState(() =>
    exampleQueries.length > 0 ? exampleQueries.map((e) => ({ query: e.query })) : undefined,
  );
  // Opened again, the explorer starts on the tab it last had open, not a new empty one.
  const [savedTab] = useState(() => savedActiveTab(graphiqlStorage));
  // REQ-1516: start the engine on arrival, not on the first Run. Sign-in already prewarms
  // (REQ-1471), which covers a session that queries soon after it starts; it does not cover the tab
  // left open past the idle window, where the shard is reaped underneath the operator. Composing a
  // query takes about as long as a cold start, so spending that time on the node provision is the
  // difference between a query that returns and one that waits 2-4 minutes first.
  useEffect(() => prewarmEngine(), []);

  const { t } = useTranslation();
  const { colorScheme } = useMantineColorScheme();
  // GraphiQL has its own light/dark theme — force it to follow the app scheme.
  const graphiqlTheme = colorScheme === "light" ? "light" : "dark";
  const { role, actingRoles } = useAuth();
  // REQ-1620: the acting role set -- under "Role: All", every active role, which the server serves
  // as their meta-role. The explorer's schema, its queries and its tools all run as that set.
  const roleHeader = actingRoles;
  const { checkedDomains } = useDomainFilter();
  const [domainSchema, setDomainSchema] = useState<GraphQLSchema | null>(null);
  // A query handed to the page (NL "Open in GraphQL", Polly), whether the page was just opened or
  // already open. Each hand-off gets its own sequence number, which remounts OpenFromNav.
  const [handed, setHanded] = useState<{ query: string; autoRun: boolean; seq: number } | null>(
    null,
  );
  useNavPayload<{ query?: string; autoRun?: boolean }>((payload) => {
    if (!payload.query) return;
    const query = payload.query;
    setHanded((prev) => ({ query, autoRun: payload.autoRun === true, seq: (prev?.seq ?? 0) + 1 }));
  });
  const [initialVisiblePlugin] = useState<string | undefined>(
    () => getStored("query:visiblePlugin") ?? undefined,
  );
  const [initialEditorTab] = useState<"variables" | "headers">(
    () => (getStored("query:editorTab") as "variables" | "headers") ?? "variables",
  );
  const [redirectFormat, setRedirectFormat] = useState(
    () => getStored("query:redirectFormat") ?? "",
  );
  const [redirectThreshold, setRedirectThreshold] = useState(
    () => getStored("query:redirectThreshold") ?? "",
  );
  const [statsEnabled, setStatsEnabled] = useState(
    () => getStored("query:statsEnabled") === "true",
  );
  const [queryTiming, setQueryTiming] = useState<QueryTiming | null>(null);
  const [redirectResult, setRedirectResult] = useState<RedirectInfo | null>(null);
  useEffect(() => subscribeQueryTiming(setQueryTiming), []);

  // Stop browser/OS password managers (iCloud Passwords, 1Password, LastPass, Bitwarden) from
  // popping saved-credential autofill when the CodeMirror editors gain focus — GraphiQL's editable
  // nodes otherwise look like fillable fields on localhost. Reapplied via MutationObserver because
  // GraphiQL rebuilds its editor DOM across tab/schema changes.
  const pageRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const root = pageRef.current;
    if (!root) return;
    const IGNORE: Record<string, string> = {
      autocomplete: "off",
      autocorrect: "off",
      autocapitalize: "off",
      spellcheck: "false",
      "data-1p-ignore": "true",
      "data-lpignore": "true",
      "data-bwignore": "true",
      "data-form-type": "other",
    };
    const suppress = () => {
      root
        .querySelectorAll<HTMLElement>('.cm-content, textarea, [contenteditable="true"]')
        .forEach((el) => {
          for (const [k, v] of Object.entries(IGNORE)) {
            if (el.getAttribute(k) !== v) el.setAttribute(k, v);
          }
        });
    };
    suppress();
    const mo = new MutationObserver(suppress);
    mo.observe(root, { childList: true, subtree: true });
    return () => mo.disconnect();
  }, []);

  // Persist which secondary editor tab (Variables/Headers) is active.
  useEffect(() => {
    const handler = (e: MouseEvent) => {
      const name = (e.target as HTMLElement).closest<HTMLElement>("[data-name]")?.dataset.name;
      if (name === "variables" || name === "headers") {
        setStored("query:editorTab", name);
      }
    };
    document.addEventListener("click", handler, true);
    return () => document.removeEventListener("click", handler, true);
  }, []);

  const [serverSchemaVersion, setServerSchemaVersion] = useState<number | null>(null);
  const [schemaError, setSchemaError] = useState<string | null>(null);

  // Poll /data/schema-version every 30s and on page focus.
  // The version counter is bumped server-side on every schema rebuild.
  useEffect(() => {
    let cancelled = false;
    const check = () => {
      fetch("/data/schema-version")
        .then((r) => r.json())
        .then((j) => {
          if (!cancelled) setServerSchemaVersion(j.version);
        })
        .catch(() => {});
    };
    check();
    const timer = setInterval(check, 30_000);
    window.addEventListener("focus", check);
    // Cross-tab: SqlPage writes provisa.schema.version to localStorage on rebuild
    const onStorage = (e: StorageEvent) => {
      if (e.key === "provisa.schema.version") check();
    };
    window.addEventListener("storage", onStorage);
    return () => {
      cancelled = true;
      clearInterval(timer);
      window.removeEventListener("focus", check);
      window.removeEventListener("storage", onStorage);
    };
  }, []);

  useEffect(() => {
    /* eslint-disable react-hooks/set-state-in-effect -- deliberate reset of externally-fetched schema state when prerequisites are absent; the effect's job is to sync domainSchema to a network introspection fetch */
    if (roleHeader === null || serverSchemaVersion === null) {
      setDomainSchema(null);
      return;
    }
    /* eslint-enable react-hooks/set-state-in-effect */
    // No domain checked narrows nothing, as on the SQL page: the role's whole schema, asked for
    // with no domain.
    const domain = [...checkedDomains].sort().join(",");
    const cacheKey = storageKey(`introspection:${roleHeader}:${domain}:${serverSchemaVersion}`, {
      session: true,
    });
    const cached = introspectedSchemas.get(cacheKey);
    if (cached) {
      setDomainSchema(cached);
      setSchemaError(null);
      return;
    }
    const controller = new AbortController();
    setSchemaError(null);
    const query = domain ? `?domain=${encodeURIComponent(domain)}` : "";
    fetch(`/data/introspection${query}`, {
      headers: { "X-Provisa-Role": roleHeader },
      signal: controller.signal,
    })
      .then((r) => r.json())
      .then((json) => {
        if (json.data) {
          const schema = buildClientSchema(json.data);
          // One schema kept for this control plane and org: those of prior schema versions go.
          const scope = storageKey("introspection:", { session: true });
          for (const k of [...introspectedSchemas.keys()]) {
            if (k.startsWith(scope)) introspectedSchemas.delete(k);
          }
          introspectedSchemas.set(cacheKey, schema);
          setDomainSchema(schema);
          setSchemaError(null);
        } else {
          setSchemaError(serverMessage(json, "Schema unavailable"));
        }
      })
      .catch((err) => {
        if (err.name !== "AbortError") setSchemaError(err.message ?? "Schema fetch failed");
      });
    return () => controller.abort();
  }, [roleHeader, checkedDomains, serverSchemaVersion]);

  const settingsRef = useRef<RedirectSettings>({
    format: redirectFormat,
    threshold: redirectThreshold,
    statsEnabled,
    onRedirect: setRedirectResult,
  });
  /* eslint-disable-next-line react-hooks/refs --
     latest-value ref: createProvisaFetch reads current redirect settings at request time; the fetcher is memoized on role only and must not be recreated when settings change */
  settingsRef.current = {
    format: REDIRECT_FORMAT_OPTIONS.find((o) => o.value === redirectFormat)?.mime ?? "",
    threshold: redirectThreshold,
    statsEnabled,
    onRedirect: setRedirectResult,
  };

  const noQuerySaidRef = useRef<(() => void) | null>(null);
  const saidNoQuery = useCallback(() => noQuerySaidRef.current?.(), []);
  const fetcher = useMemo((): Fetcher | null => {
    if (roleHeader === null) return null;
    const roleId = roleHeader;
    /* eslint-disable-next-line react-hooks/refs --
       latest-value ref intentionally passed to the fetch wrapper; it is dereferenced per-request inside createProvisaFetch, never during render */
    const provisaFetch = createProvisaFetch(settingsRef);
    return (request, opts) => {
      // No statement in the editor (blank, or comments alone): the response says so, nothing is sent.
      if (hasNoStatement(request.query ?? "", "graphql")) {
        return (async function* () {
          saidNoQuery();
          yield* [];
        })();
      }
      // The response this run shows is kept with this query.
      noteRun(request.query ?? "");
      // Each run its own controller: GraphiQL's stop aborts this run's request, and no other.
      const controller = new AbortController();
      const stopped = () => controller.signal.reason === STOPPED;
      // Detect subscription operations and stream via SSE
      let isSubscription = false;
      try {
        const doc = parse(request.query ?? "");
        const op = getOperationAST(doc, request.operationName ?? undefined);
        isSubscription = op?.operation === "subscription";
      } catch {
        // unparseable — fall through to server
      }

      async function* subscriptionFrames() {
        try {
          const response = await fetch("/data/graphql", {
            method: "POST",
            headers: {
              "Content-Type": "application/json",
              Accept: "text/event-stream",
              "X-Provisa-Role": roleId,
            },
            body: JSON.stringify({
              query: request.query,
              variables: request.variables,
              operationName: request.operationName,
            }),
            signal: controller.signal,
          });
          if (!response.ok || !response.body) {
            yield { errors: [{ message: `HTTP ${response.status}` }] };
            return;
          }
          const reader = response.body.getReader();
          const decoder = new TextDecoder();
          let buffer = "";
          while (true) {
            const { done, value } = await reader.read();
            if (done) break;
            buffer += decoder.decode(value, { stream: true });
            const chunks = buffer.split("\n\n");
            buffer = chunks.pop() ?? "";
            for (const chunk of chunks) {
              const dataLine = chunk.split("\n").find((l) => l.startsWith("data: "));
              if (!dataLine) continue;
              const raw = dataLine.slice(6).trim();
              if (!raw) continue;
              if (stopped()) return;
              try {
                // A frame naming why the stream ended is shown from the server-error catalog.
                yield localizedStreamFrame(JSON.parse(raw));
              } catch {
                // skip malformed
              }
            }
          }
        } finally {
          controller.abort();
        }
      }

      async function* answers() {
        try {
          if (isSubscription) {
            yield* subscriptionFrames();
            return;
          }
          // Non-subscription: the standard fetcher, its request under this run's controller.
          const base = createGraphiQLFetcher({
            url: `/data/graphql`,
            headers: { "X-Provisa-Role": roleId },
            fetch: (input, init) => provisaFetch(input, init, controller),
          });
          // base() is async, so it returns Promise<AsyncGenerator|ExecutionResult>; each answer
          // that comes after the run was stopped is dropped.
          const result = await base(request, opts);
          if (stopped()) return;
          if (
            result &&
            typeof (result as { [Symbol.asyncIterator]?: unknown })[Symbol.asyncIterator] ===
              "function"
          ) {
            for await (const part of result as AsyncIterable<unknown>) {
              if (stopped()) return;
              yield part;
            }
          } else {
            yield result;
          }
        } catch (err) {
          // Stopped: the abort is the stop, said by Stop itself; nothing more is answered.
          if (stopped()) return;
          throw err;
        }
      }

      return stoppable(answers(), controller);
    };
  }, [roleHeader, saidNoQuery]);

  const provisaPlugin = useMemo(() => {
    if (roleHeader === null) return null;
    return provisaToolsPlugin(roleHeader);
  }, [roleHeader]);

  const plugins = useMemo(
    () => (provisaPlugin ? [syncedExplorerPlugin, provisaPlugin] : null),
    [provisaPlugin],
  );

  const onFormatChange = useCallback((value: string | null) => {
    const v = value ?? "";
    setStored("query:redirectFormat", v);
    setRedirectFormat(v);
  }, []);
  const onThresholdChange = useCallback((value: string | number) => {
    const v = value === "" ? "" : String(value);
    setStored("query:redirectThreshold", v);
    setRedirectThreshold(v);
  }, []);
  const onStatsChange = useCallback((e: React.ChangeEvent<HTMLInputElement>) => {
    setStatsEnabled(e.currentTarget.checked);
    setStored("query:statsEnabled", String(e.currentTarget.checked));
  }, []);
  const onPluginVisibilityChange = useCallback(
    (plugin: { title: string } | null) => setStored("query:visiblePlugin", plugin?.title ?? ""),
    [],
  );

  /* eslint-disable-next-line react-hooks/refs --
     the fetcher reads noQuerySaidRef at run time, inside saidNoQuery, never during render */
  if (!role || !fetcher || !plugins)
    return (
      <ExploreShell testId="query-page" className="query-page">
        {t("queryPage.selectRole")}
      </ExploreShell>
    );

  return (
    <div className="query-page-root" ref={pageRef}>
      <ExploreShell
        testId="query-page"
        className="query-page"
        toolbar={
          <Group className="query-options" gap="md" wrap="nowrap">
            <Group gap="xs" wrap="nowrap">
              <Text size="xs" fw={500}>
                {t("queryPage.redirectLabel")}
              </Text>
              <Select
                size="xs"
                aria-label={t("queryPage.redirectLabel")}
                data-testid="redirect-format-select"
                data={REDIRECT_FORMAT_OPTIONS.map((o) => ({
                  value: o.value,
                  label: t(o.labelKey),
                }))}
                value={redirectFormat}
                onChange={onFormatChange}
                allowDeselect={false}
                w={140}
              />
            </Group>
            <NumberInput
              label={t("queryPage.thresholdLabel")}
              size="xs"
              min={0}
              placeholder={t("queryPage.thresholdPlaceholder")}
              value={redirectThreshold === "" ? "" : Number(redirectThreshold)}
              onChange={onThresholdChange}
              data-testid="redirect-threshold-input"
              w={100}
              style={{ visibility: redirectFormat ? "visible" : "hidden" }}
            />
            <Text
              className="query-hint"
              size="xs"
              fs="italic"
              c="dimmed"
              style={{ visibility: redirectFormat && !redirectThreshold ? "visible" : "hidden" }}
            >
              {t("queryPage.redirectHint")}
            </Text>
            {queryTiming !== null && <RunTimings timing={queryTiming} />}
            <Checkbox
              label={t("queryPage.queryStats")}
              checked={statsEnabled}
              onChange={onStatsChange}
              data-testid="query-stats-checkbox"
              ml={queryTiming !== null ? undefined : "auto"}
            />
          </Group>
        }
      >
        {schemaError && (
          <Alert color="red" variant="light" py={4} radius={0}>
            {t("queryPage.schemaError", { message: schemaError })}
          </Alert>
        )}
        {redirectResult && (
          <Alert color={redirectResult.note ? "yellow" : "green"} variant="light" py={4} radius={0}>
            <Group gap="md" wrap="nowrap">
              <Text size="xs" c={redirectResult.note ? "yellow.8" : "green"}>
                {t("queryPage.redirectReady", {
                  rowCount: redirectResult.row_count,
                  contentType: redirectResult.content_type,
                })}
              </Text>
              <Text
                component="a"
                href={redirectResult.url}
                download
                size="xs"
                fw={600}
                c="green"
                td="underline"
              >
                {t("queryPage.download")}
              </Text>
              <ActionIcon
                variant="transparent"
                color={redirectResult.note ? "yellow" : "green"}
                size="sm"
                ml="auto"
                aria-label={t("queryPage.dismissRedirect")}
                onClick={() => setRedirectResult(null)}
              >
                <X size={14} />
              </ActionIcon>
            </Group>
            {redirectResult.note && (
              <Text size="xs" c="yellow.8" mt={2}>
                {redirectResult.note}
              </Text>
            )}
          </Alert>
        )}
        <GraphiQL
          fetcher={fetcher}
          plugins={plugins}
          forcedTheme={graphiqlTheme}
          // The checked domains' schema, or none while it loads or when it failed. Never undefined:
          // GraphiQL would then introspect through the fetcher, which answers with the role's
          // whole schema, every domain the navbar's Domains filter left out included.
          schema={domainSchema}
          visiblePlugin={initialVisiblePlugin}
          onTogglePluginVisibility={onPluginVisibilityChange}
          defaultEditorToolsVisibility={initialEditorTab}
          shouldPersistHeaders
          storage={graphiqlStorage}
          defaultTabs={defaultTabs}
          initialQuery={savedTab?.query}
          initialVariables={savedTab?.variables}
          initialHeaders={savedTab?.headers}
        >
          <GraphiQL.Toolbar>
            {({ prettify, merge, copy }) => (
              <>
                <StopQuery />
                <NoQueryResponse saidRef={noQuerySaidRef} />
                {prettify}
                {merge}
                {copy}
              </>
            )}
          </GraphiQL.Toolbar>
          <PublishToScreen />
          {handed && <OpenFromNav key={handed.seq} query={handed.query} autoRun={handed.autoRun} />}
          <GraphiQL.Footer>
            <ResponseTableOverlay />
            <HeadersQuickInsert />
          </GraphiQL.Footer>
        </GraphiQL>
      </ExploreShell>
    </div>
  );
}
