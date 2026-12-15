// Copyright (c) 2026 Kenneth Stott
// Canary: f4a2c9b7-3e1d-4f5a-8b2e-7c6d1a9f4e3b
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { hasNoStatement } from "../lib/noStatement";
import { NoQueryMessage } from "../components/NoQueryMessage";
import { useState, useCallback, useRef, useEffect, useMemo } from "react";
import { useNavPayload } from "../hooks/useNavPayload";
import { useTranslation } from "react-i18next";
import { useDomainFilter } from "../context/DomainFilterContext";
import { useViewDomains } from "../lib/viewDomains";
import { selectedDomainsQuery } from "../api/selectedDomains";
import { GraphFrame } from "../components/graph/GraphFrame";
import {
  type FrameData,
  type FrameView,
  type GraphView,
  type RelLineOverride,
  type GNode,
  type GEdge,
  type DropNotice,
} from "../components/graph/graph-model";
import {
  useRelationships,
  useAllRelationships,
  useUpsertRelationship,
  useTables,
} from "../hooks/useAdminQueries";
import { tableRef } from "../components/relationships/relationship-types";
import { useAuth } from "../context/AuthContext";
import { uuid } from "../lib/uuid";
import "./GraphPage.css";
import { ExploreMain, ExploreShell, ResultPanel } from "../components/explore";
import {
  useLocalStorage,
  graphStateOf,
  saveGraphState,
  useSavedGraphState,
  settingKey,
  type GraphLanguage,
} from "../components/graph/graph-persistence";
import {
  pickedQuery,
  pillQuery,
  refusalOf,
  sparqlStatement,
  SPARQL_ACCEPT,
  withUsedPrefixes,
} from "../components/graph/sparql";
import { useSparqlExplorer } from "../components/graph/useSparqlExplorer";
import { SparqlEndpointBar } from "../components/graph/SparqlEndpointBar";
import {
  SparqlVocabularyPanel,
  type VocabularyPick,
} from "../components/graph/SparqlVocabularyPanel";
import type { Favorite } from "../components/graph/graph-persistence";
import type {
  SchemaNodeLabel,
  SchemaRel,
  CypherSchema,
  GraphCounts,
} from "../components/graph/graph-schema-types";
import { Sidebar } from "../components/graph/GraphSidebar";
import { SessionPills } from "../components/graph/SessionPills";
import { QueryBar } from "../components/graph/QueryBar";
import { GraphStreamEmpty } from "../components/graph/GraphStreamEmpty";
import { NativeFilterModal } from "../components/graph/graph-context-menus";
import { GraphExportModal } from "../components/graph/GraphExportModal";
import { buildDropExpansion, nativeFilterClauses } from "./graph-drop";
import { compoundLabelOf, inSelectedDomains } from "../components/graph/dropPath";
import {
  allNodesQuery,
  allRelsQuery,
  propertyKeyQuery,
  relTypeQuery,
} from "../components/graph/sidebarQueries";
import { useFramePaths, usePathScope } from "./use-frame-paths";
import { getStored, getStoredJson, removeStored, setStored } from "../lib/browserStorage";
import type { ExplorerHold } from "../lib/explorerHandoff";
import { useMaxNodes } from "../components/graph/graph-drawing";
import {
  cypherError,
  frameStatement,
  showing,
  type CypherAnswer,
} from "../components/graph/frameStatements";

// ── Main page ─────────────────────────────────────────────────────────────────
export function GraphPage({ language = "cypher" }: { language?: GraphLanguage } = {}) {
  const { t } = useTranslation();
  // REQ-2135: Cypher and SPARQL share this page, each with its own frames, history, favorites and
  // settings; SPARQL's vocabulary stands where Cypher's labels are.
  const graphState = graphStateOf(language);
  const sparql = language === "sparql";
  // The last run had no statement in the editor: the stream says so.
  const [noQuery, setNoQuery] = useState(false);
  const { role, selectedRoles, loading: authLoading } = useAuth();
  // REQ-1620: under "Role: All" the acting set is every active role, sent as one
  // comma-separated X-Provisa-Role so the server unions their domain_access — sending only
  // role.id (the first of the set) silently narrowed every graph-page request to one role.
  const roleHeaderValue =
    selectedRoles.length > 0 ? selectedRoles.map((r) => r.id).join(",") : role?.id;
  const { checkedDomains } = useDomainFilter();
  // REQ-2376: a statement's wildcards reach only the navbar filter's selection (null: none).
  const viewDomains = useViewDomains();
  // A query forwarded from NL "Open in Cypher" or the guided tour, captured ONCE at mount.
  // Consumed after auth resolves so it runs exactly once with the correct role (see below).
  // REQ-1472: the localStorage handoff is READ here but deleted only where it is actually run.
  // OnboardGate renders PageLoading instead of its children while /auth/me is in flight, so this
  // page can mount, unmount and remount before the run effect ever fires; deleting the key at
  // mount lost the query on that remount and the frame never appeared at all.
  // A query to run: the guided tour's localStorage hand-off at mount, then one per navigation
  // hand-off (useNavPayload below), whether the page was just opened or already open. Each has its
  // own sequence number, and the run effect runs each one once.
  const [forwarded, setForwarded] = useState<{
    query: string;
    seq: number;
    view?: FrameView;
  } | null>(() => {
    const pending = getStored(settingKey(language, "pending_query"));
    return pending ? { query: pending, seq: 0 } : null;
  });
  const ranSeqRef = useRef<number | null>(null);
  // The frame the last forwarded query runs in.
  const [handoffFrameId, setHandoffFrameId] = useState<string | null>(null);
  const [frames, setFrames] = useState<FrameData[]>(graphState.frames);
  const [history, setHistory] = useState<string[]>(graphState.history);
  const [historyQuery, setHistoryQuery] = useState<string | null>(null);
  // The saved frames live in IndexedDB: the page renders at once and they arrive just after.
  useSavedGraphState(graphState, setFrames, setHistory, setHistoryQuery);
  // A view a navigation asks for, by frame: applied by the frame once per seq.
  const [frameViews, setFrameViews] = useState<Record<string, FrameView>>({});
  const viewSeqRef = useRef(0);
  useNavPayload<{ query?: string; hold?: ExplorerHold; view?: GraphView }>((payload) => {
    const { maxNodes: requestedMax, ...frameView } = payload.view ?? {};
    if (requestedMax !== undefined) setMaxNodes(requestedMax);
    const view: FrameView | undefined =
      Object.keys(frameView).length > 0 ? { ...frameView, seq: ++viewSeqRef.current } : undefined;
    if (payload.query) {
      const query = payload.query;
      // REQ-1159: a handed query runs, once per navigation, unless it is held (a command that
      // writes, or parameter placeholders to fill): then it fills the editor, waiting for Run.
      if (payload.hold) setHistoryQuery(query);
      else {
        setForwarded((prev) => ({ query, seq: (prev?.seq ?? 0) + 1, view }));
        // REQ-2010: the frame the last hand-off ran in is no longer the one waited on. Cleared
        // with the hand-off, so the page reports it taken without the step before's status,
        // before the run effect switches to the new frame.
        setHandoffFrameId(null);
      }
      return;
    }
    // No query: the view is for the frame on screen, the newest one, and its query is kept.
    const newest = framesRef.current[0];
    if (view && newest) setFrameViews((views) => ({ ...views, [newest.id]: view }));
  });
  const [schemaNodeLabels, setSchemaNodeLabels] = useState<SchemaNodeLabel[]>([]);
  const [schemaRels, setSchemaRels] = useState<SchemaRel[]>([]);
  // The viewer's max-nodes setting: the most distinct nodes a frame draws.
  const [maxNodes, setMaxNodes] = useMaxNodes();
  const [schemaLoading, setSchemaLoading] = useState(true);
  // Why /data/graph-schema gave no schema (a refused request, or none reached); null when it did.
  const [schemaError, setSchemaError] = useState<string | null>(null);
  // What /data/graph-counts last said for this role and domain selection; null until it has.
  const [counts, setCounts] = useState<GraphCounts | null>(null);
  // Why /data/graph-counts gave no counts (a refused request, or none reached); null when it did.
  const [countsError, setCountsError] = useState<string | null>(null);
  const [sidebarWidth, setSidebarWidth] = useLocalStorage<number>(
    settingKey(language, "sidebarWidth"),
    // SPARQL's vocabulary carries more than Cypher's labels: nested sections, and prefixed names.
    sparql ? 340 : 240,
  );
  const [activeLabel, setActiveLabel] = useState<string | null>(null);
  // How many statements said they changed the graph session (REQ-2176).
  const [sessionChanges, setSessionChanges] = useState(0);
  const [colorOverrides, setColorOverrides] = useLocalStorage<Record<string, string>>(
    settingKey(language, "colorOverrides"),
    {},
  );
  const [sizeOverrides, setSizeOverrides] = useLocalStorage<Record<string, number>>(
    settingKey(language, "sizeOverrides"),
    {},
  );
  const [labelProperty, setLabelProperty] = useLocalStorage<Record<string, string>>(
    settingKey(language, "labelProperty"),
    {},
  );
  const [sizeByProperty, setSizeByProperty] = useLocalStorage<Record<string, string>>(
    settingKey(language, "sizeByProperty"),
    {},
  );
  const [sizeMultiplier, setSizeMultiplier] = useLocalStorage<Record<string, number>>(
    settingKey(language, "sizeMultiplier"),
    {},
  );
  const [autoImpute, setAutoImpute] = useLocalStorage<boolean>(
    settingKey(language, "autoImpute"),
    false,
  );
  const [favorites, setFavorites] = useLocalStorage<Favorite[]>(
    settingKey(language, "favorites"),
    [],
  );
  const [relLineOverrides, setRelLineOverrides] = useLocalStorage<Record<string, RelLineOverride>>(
    settingKey(language, "relLineOverrides"),
    {},
  );
  const { relationships: adminRels, refetch: refetchRelationships } = useRelationships();
  // Graph traversal (drag-drop discovery, expand/collapse, exclude-node rewriting) needs the full
  // relationship set including meta:%-prefixed system relationships (e.g. HAS_TABLE_COLUMNS) — the
  // same set Auto Impute Relationships already queries server-side. `adminRels` stays scoped to the
  // `relationships` GraphQL field (meta:% excluded) because it also backs relationship-alias editing,
  // where system-generated rows must stay read-only.
  const { relationships: graphRels } = useAllRelationships();
  const { upsertRelationship } = useUpsertRelationship();
  // The name a relationship's save takes for each table: its alias, else its table name.
  const { tables } = useTables({ columns: false });
  const [nfModal, setNfModal] = useState<{
    label: string;
    filterColumns: { name: string; type: string }[];
    onConfirm: (params: Record<string, string>) => void;
  } | null>(null);
  const [showExportModal, setShowExportModal] = useState(false);
  const effectiveDataRef = useRef<
    Map<string, { nodes: Map<string, GNode>; edges: Map<string, GEdge> }>
  >(new Map());
  const [numericPropsByLabel, setNumericPropsByLabel] = useState<Record<string, string[]>>({});
  const onEffectiveDataChange = useCallback(
    (frameId: string, nodes: Map<string, GNode>, edges: Map<string, GEdge>) => {
      effectiveDataRef.current.set(frameId, { nodes, edges });
      const acc: Record<string, Set<string>> = {};
      effectiveDataRef.current.forEach((frame) => {
        frame.nodes.forEach((n) => {
          const label = n.tableLabel;
          if (!acc[label]) acc[label] = new Set();
          Object.entries(n.properties).forEach(([k, v]) => {
            if (typeof v === "number") acc[label].add(k);
          });
        });
      });
      setNumericPropsByLabel(Object.fromEntries(Object.entries(acc).map(([k, v]) => [k, [...v]])));
    },
    [],
  );
  const clusterMapRef = useRef<
    Record<string, { scl1: number | null; scl2: number | null; scl3: number | null }>
  >({});

  const handleAddFavorite = useCallback(
    (query: string) => {
      const trimmed = query.trim();
      setFavorites((prev) => {
        const existing = prev.find((f) => f.query === trimmed);
        if (existing) return prev.filter((f) => f.query !== trimmed);
        const label = trimmed.split("\n")[0].slice(0, 50);
        const id = `${Date.now()}-${Math.random().toString(36).slice(2, 7)}`;
        return [...prev, { id, query: trimmed, label, ts: Date.now() }];
      });
    },
    [setFavorites],
  );

  const handleFavoriteDelete = useCallback(
    (id: string) => {
      setFavorites((prev) => prev.filter((f) => f.id !== id));
    },
    [setFavorites],
  );

  const isFavorited = useCallback(
    (query: string) => {
      return favorites.some((f) => f.query === query.trim());
    },
    [favorites],
  );

  // REQ-2135: what a frame's expansion or drop merges changes that frame.
  const changeFrame = useCallback(
    (id: string, change: (frame: FrameData) => Partial<FrameData>) => {
      setFrames((f) => {
        const next = f.map((fr) => (fr.id === id ? { ...fr, ...change(fr) } : fr));
        graphState.frames = next;
        saveGraphState(graphState);
        return next;
      });
    },
    [graphState],
  );
  const framesRef = useRef(frames);
  framesRef.current = frames;
  const {
    vocabulary,
    vocabularyError,
    prefixes,
    framePrefixes,
    classProperties,
    prefixEdits,
    setPrefixEdits,
    expandResource,
    describeResource,
    describeResources,
  } = useSparqlExplorer({ active: sparql, roleHeader: roleHeaderValue, framesRef, changeFrame });

  // Fetch schema when role changes via dedicated graph-schema endpoint. The SPARQL view reads it too:
  // its labels' domains are where a drop's path may go (REQ-2135).
  useEffect(() => {
    setSchemaLoading(true);
    const headers: Record<string, string> = {};
    if (roleHeaderValue) headers["X-Provisa-Role"] = roleHeaderValue;
    fetch("/data/graph-schema", { headers })
      .then(async (r) => {
        // A refused request's body is its error, never a schema.
        if (!r.ok) throw new Error(refusalOf(await r.text()));
        return r.json();
      })
      .then((data) => {
        const nodeLabels: SchemaNodeLabel[] = (data.node_labels ?? []).map(
          (n: {
            label: string;
            domain_label: string | null;
            domain_id: string | null;
            system_domain: boolean;
            table_label: string;
            table_id: number;
            properties: string[];
            pk_columns: string[];
            id_column?: string;
            native_filter_columns?: { name: string; type: string }[];
            property_types?: Record<string, string>;
            scl1?: number | null;
            scl2?: number | null;
            scl3?: number | null;
          }) => ({
            domainLabel: n.domain_label ?? null,
            domainId: n.domain_id ?? null,
            systemDomain: n.system_domain,
            tableLabel: n.table_label,
            tableId: n.table_id,
            properties: n.properties ?? [],
            pkColumns: n.pk_columns ?? [],
            idColumn: n.id_column ?? null,
            nativeFilterColumns: n.native_filter_columns ?? [],
            propertyTypes: n.property_types ?? {},
            scl1: n.scl1 ?? null,
            scl2: n.scl2 ?? null,
            scl3: n.scl3 ?? null,
          }),
        );
        const seenRel = new Set<string>();
        const rels: SchemaRel[] = (data.relationship_types ?? [])
          .filter((r: { type: string; source: string; target: string }) => {
            const key = `${r.type}::${r.source ?? ""}→${r.target ?? ""}`;
            if (seenRel.has(key)) return false;
            seenRel.add(key);
            return true;
          })
          .map(
            (r: {
              type: string;
              source: string;
              target: string;
              properties?: string[];
              join: string;
              constant_source: boolean;
            }) => ({
              type: r.type,
              source: r.source ?? "",
              target: r.target ?? "",
              properties: r.properties ?? [],
              join: r.join,
              constantSource: r.constant_source,
            }),
          );
        const seen = new Set<string>();
        const uniqueNodeLabels = nodeLabels.filter((n) => {
          const key = n.domainLabel ? `${n.domainLabel}:${n.tableLabel}` : n.tableLabel;
          if (seen.has(key)) return false;
          seen.add(key);
          return true;
        });
        const newClusterMap: Record<
          string,
          { scl1: number | null; scl2: number | null; scl3: number | null }
        > = {};
        for (const node of uniqueNodeLabels) {
          const entry = { scl1: node.scl1, scl2: node.scl2, scl3: node.scl3 };
          newClusterMap[node.tableLabel] = entry;
          if (node.domainLabel) newClusterMap[`${node.domainLabel}:${node.tableLabel}`] = entry;
        }
        clusterMapRef.current = newClusterMap;
        setSchemaNodeLabels(uniqueNodeLabels);
        setSchemaRels(rels.sort((a, b) => a.type.localeCompare(b.type)));
        setSchemaError(null);
      })
      .catch((e: unknown) => {
        setSchemaNodeLabels([]);
        setSchemaRels([]);
        setSchemaError(e instanceof Error ? e.message : String(e));
      })
      .finally(() => setSchemaLoading(false));
  }, [roleHeaderValue]);

  useEffect(() => {
    // The counts are the Cypher sidebar's; the SPARQL view shows none.
    if (sparql) return;
    if (schemaNodeLabels.length === 0 && schemaRels.length === 0) return;
    const headers: Record<string, string> = {};
    if (roleHeaderValue) headers["X-Provisa-Role"] = roleHeaderValue;
    // REQ-2376: the sweep is a listing, so it counts only the navbar filter's selection (and the
    // system domains); no selection is no narrowing.
    const domainsKey = viewDomains === null ? "" : [...viewDomains].sort().join(",");
    // v3: only counts are stored (a v2 entry could hold a refused request's error body).
    const countsKey = `provisa.graph.counts.v3.${roleHeaderValue ?? "default"}.${domainsKey}`;
    setCounts(getStoredJson<GraphCounts>(countsKey));
    fetch(`/data/graph-counts${selectedDomainsQuery(viewDomains)}`, { headers })
      .then(async (r) => {
        // A refused request's body is its error, never counts: shown, and not stored.
        if (!r.ok) throw new Error(refusalOf(await r.text()));
        return (await r.json()) as GraphCounts;
      })
      .then((data) => {
        setCounts(data);
        setCountsError(null);
        setStored(countsKey, JSON.stringify(data));
      })
      .catch((e: unknown) => {
        setCounts(null);
        setCountsError(e instanceof Error ? e.message : String(e));
      });
  }, [schemaNodeLabels, schemaRels, roleHeaderValue, viewDomains, sparql]);

  // Each frame's request still out, by frame: its token and the controller that aborts it. A frame
  // shows only the answer to its latest request: a newer request, Stop, or closing the frame takes
  // the entry away, and an answer whose token is no longer the frame's is dropped.
  const requests = useRef(new Map<string, { token: number; controller: AbortController }>());
  const lastToken = useRef(0);

  // Run ``query`` and put what it answered in frame ``id``: one result per statement it holds.
  const answer = useCallback(
    async (id: string, query: string, start: number) => {
      requests.current.get(id)?.controller.abort();
      const token = ++lastToken.current;
      const controller = new AbortController();
      requests.current.set(id, { token, controller });
      const current = () => requests.current.get(id)?.token === token;
      /** Shows ``change`` in the frame when this is still its latest request, which then ends. */
      const settle = (change: (fr: FrameData) => Partial<FrameData>) => {
        if (!current()) return;
        requests.current.delete(id);
        changeFrame(id, change);
      };
      try {
        if (sparql) {
          // REQ-2135: one SPARQL query, answered in the form it asks for (rows, or triples drawn).
          const hdrs: Record<string, string> = {
            "Content-Type": "application/sparql-query",
            Accept: SPARQL_ACCEPT,
          };
          if (roleHeaderValue) hdrs["X-Provisa-Role"] = roleHeaderValue;
          const res = await fetch(`/data/sparql${selectedDomainsQuery(viewDomains)}`, {
            method: "POST",
            headers: hdrs,
            body: query,
            signal: controller.signal,
          });
          const statement = await sparqlStatement(query, res, framePrefixes);
          const elapsed = Date.now() - start;
          settle(() => ({ ...showing(statement), elapsed }));
          return;
        }
        const hdrs: Record<string, string> = { "Content-Type": "application/json" };
        if (roleHeaderValue) hdrs["X-Provisa-Role"] = roleHeaderValue;
        hdrs["X-Provisa-Stats"] = "true";
        // The box may hold several statements, as Neo4j Browser's editor does: the server splits
        // them and answers each on its own, in order; the frame shows one at a time.
        const res = await fetch(`/data/cypher${selectedDomainsQuery(viewDomains)}`, {
          method: "POST",
          headers: hdrs,
          body: JSON.stringify({ query, params: {}, results: "each" }),
          signal: controller.signal,
        });
        const elapsed = Date.now() - start;
        if (!res.ok) {
          const text = await res.text();
          let refused: { error: string; violations?: string[] };
          try {
            refused = cypherError(JSON.parse(text), res.status);
          } catch {
            refused = { error: text }; // no JSON body (a proxy's page): the response as it came
          }
          settle(() => ({ status: "error" as const, violations: undefined, ...refused }));
          return;
        }
        const { results, session_changed } = (await res.json()) as {
          results: CypherAnswer[];
          session_changed?: boolean;
        };
        // A statement that changed the user's graph session: its pills are read again, whether
        // or not this frame still shows the answer (the session changed regardless).
        if (session_changed) setSessionChanges((n) => n + 1);
        const statements = results.map((r) => frameStatement(r, maxNodes, clusterMapRef.current));
        settle(() =>
          statements.length === 0
            ? { status: "done" as const, elapsed }
            : {
                ...showing(statements[0]),
                elapsed,
                statements: statements.length > 1 ? statements : undefined,
                statementIndex: 0,
              },
        );
      } catch (err) {
        // A request aborted by Stop or by a newer request is no longer this frame's: what Stop
        // shows, or the newer answer, stands. Any other failure is the frame's error.
        if (controller.signal.aborted) return;
        settle(() => ({ status: "error" as const, error: String(err) }));
      }
    },
    [roleHeaderValue, maxNodes, sparql, framePrefixes, changeFrame, viewDomains],
  );

  /** Stop frame ``id``: its request, if one is out, is aborted, and a frame still running says it
   *  was stopped. */
  const stopFrame = useCallback(
    (id: string) => {
      requests.current.get(id)?.controller.abort();
      requests.current.delete(id);
      changeFrame(id, (fr) => (fr.status === "loading" ? { status: "stopped" as const } : {}));
    },
    [changeFrame],
  );

  /** Stop every frame still running. */
  const stopAll = useCallback(() => {
    for (const fr of framesRef.current) if (fr.status === "loading") stopFrame(fr.id);
  }, [stopFrame]);

  // REQ-2135: what a SPARQL query is sent as, and so what its frame shows: the panel's prefixes it
  // uses and does not declare, written out, so the text stands alone wherever it is copied.
  const asSent = useCallback(
    (query: string) => (sparql ? withUsedPrefixes(query, framePrefixes) : query),
    [sparql, framePrefixes],
  );

  // One statement's result, of the frame's, shown: its drawing, rows and error.
  const showStatement = useCallback(
    (id: string, index: number) => {
      setFrames((f) => {
        const next = f.map((fr) =>
          fr.id === id && fr.statements
            ? { ...fr, ...showing(fr.statements[index]), statementIndex: index }
            : fr,
        );
        graphState.frames = next;
        saveGraphState(graphState);
        return next;
      });
    },
    [graphState],
  );

  const runQuery = useCallback(
    async (typed: string, view?: FrameView, frameId?: string) => {
      // No statement in the editor (blank, or comments alone): said in the stream, nothing sent.
      if (hasNoStatement(typed, language)) {
        setNoQuery(true);
        return;
      }
      setNoQuery(false);
      const query = asSent(typed);
      const id = frameId ?? uuid();
      if (view) setFrameViews((views) => ({ ...views, [id]: view }));
      const start = Date.now();
      setFrames((f) => {
        const next = [
          {
            id,
            query,
            status: "loading" as const,
            nodes: new Map(),
            edges: new Map(),
            rows: [],
            columns: [],
          },
          ...f,
        ];
        graphState.frames = next;
        saveGraphState(graphState);
        return next;
      });
      setHistory((h) => {
        const next = [query, ...h.filter((q) => q !== query).slice(0, 49)];
        graphState.history = next;
        saveGraphState(graphState);
        return next;
      });
      await answer(id, query, start);
    },
    [answer, asSent, graphState, language],
  );

  // Auto-execute a query forwarded from another page (e.g. NL "Open in Cypher", or the Cypher panel).
  useEffect(() => {
    // Run a query forwarded from NL "Open in Cypher" / the guided tour. `runQuery` depends
    // on `role`, which resolves asynchronously — running on mount would fire with no role
    // (wrong/empty result) and again when role loads (a duplicate frame). Wait until auth
    // has resolved, then run exactly once with the correct role.
    if (authLoading || !forwarded || ranSeqRef.current === forwarded.seq) return;
    ranSeqRef.current = forwarded.seq;
    removeStored(settingKey(language, "pending_query"));
    setHistoryQuery(forwarded.query);
    const frameId = uuid();
    setHandoffFrameId(frameId);
    runQuery(forwarded.query, forwarded.view, frameId);
  }, [runQuery, authLoading, forwarded, language]);

  const closeFrame = useCallback(
    (id: string) => {
      // A closed frame reads no answer: its request, if one is out, is aborted.
      requests.current.get(id)?.controller.abort();
      requests.current.delete(id);
      setFrames((f) => {
        const next = f.filter((fr) => fr.id !== id);
        graphState.frames = next;
        saveGraphState(graphState);
        return next;
      });
    },
    [graphState],
  );

  const handlePin = useCallback(
    (id: string) => {
      setFrames((f) => {
        const next = f.map((fr) => (fr.id === id ? { ...fr, pinned: !fr.pinned } : fr));
        graphState.frames = next;
        saveGraphState(graphState);
        return next;
      });
    },
    [graphState],
  );

  // pkMap covers ALL schema nodes — pk lookup is independent of the domain visibility filter
  const { pkMap, labelToTableLabel, labelToTableId } = useMemo(() => {
    const pk: Record<string, string[]> = {};
    const l2t: Record<string, string> = {};
    const l2id: Record<string, number> = {};
    for (const node of schemaNodeLabels) {
      const compoundLabel = node.domainLabel
        ? `${node.domainLabel}:${node.tableLabel}`
        : node.tableLabel;
      pk[compoundLabel] =
        node.pkColumns.length > 0 ? node.pkColumns : node.idColumn ? [node.idColumn] : [];
      l2t[compoundLabel] = node.tableLabel;
      l2id[compoundLabel] = node.tableId;
    }
    return { pkMap: pk, labelToTableLabel: l2t, labelToTableId: l2id };
  }, [schemaNodeLabels]);

  const rerunFrame = useCallback(
    async (id: string, typed: string, drop?: { notices: DropNotice[]; limit?: number }) => {
      if (!typed) return;
      const query = asSent(typed);
      const start = Date.now();
      setFrames((f) => {
        const next = f.map((fr) =>
          fr.id === id
            ? {
                ...fr,
                dropped: drop !== undefined,
                dropNotices: drop?.notices,
                dropLimit: drop?.limit,
                query,
                status: "loading" as const,
                nodes: new Map(),
                edges: new Map(),
                rows: [],
                columns: [],
                elapsed: undefined,
                error: undefined,
                redirect: undefined,
                truncated: undefined,
                statements: undefined,
                statementIndex: undefined,
                sparqlExpansions: undefined,
                sparqlMerge: undefined,
                sparqlDescribed: undefined,
              }
            : fr,
        );
        graphState.frames = next;
        saveGraphState(graphState);
        return next;
      });
      await answer(id, query, start);
    },
    [answer, asSent, graphState],
  );

  const { parameterized, pathScope } = usePathScope(schemaNodeLabels, checkedDomains);

  // A label dropped on a frame joins it along a path of named labels and types; a domain dropped
  // joins the nearest of its tables the same way (REQ-2376: never a hop of no type to its label).
  const dropOn = useCallback(
    (frameId: string, name: string, targets: string[]) => {
      const frame = framesRef.current.find((fr) => fr.id === frameId);
      if (!frame) return;
      const done = buildDropExpansion(
        frame.query,
        name,
        schemaRels,
        parameterized,
        pathScope,
        targets,
      );
      if ("refused" in done) {
        const { refused } = done;
        changeFrame(frameId, () => ({ dropNotices: [refused], dropLimit: undefined }));
        return;
      }
      rerunFrame(frameId, done.query, { notices: done.notices });
    },
    [changeFrame, rerunFrame, schemaRels, parameterized, pathScope],
  );
  const onTableDrop = useCallback(
    (frameId: string, compoundLabel: string) => dropOn(frameId, compoundLabel, [compoundLabel]),
    [dropOn],
  );
  const onDomainDrop = useCallback(
    (frameId: string, domainLabel: string) =>
      dropOn(
        frameId,
        domainLabel,
        schemaNodeLabels.filter((n) => n.domainLabel === domainLabel).map(compoundLabelOf),
      ),
    [dropOn, schemaNodeLabels],
  );

  const { onSparqlDrop, onNodePath } = useFramePaths({
    framesRef,
    vocabulary,
    prefixes,
    pkMap,
    schemaRels,
    parameterized,
    pathScope,
    changeFrame,
    rerunFrame,
    runQuery,
  });

  const handleColorChange = useCallback(
    (label: string, color: string) => {
      setColorOverrides((prev) => ({ ...prev, [label]: color }));
    },
    [setColorOverrides],
  );

  const handleSizeChange = useCallback(
    (label: string, size: number) => {
      setSizeOverrides((prev) => ({ ...prev, [label]: size }));
    },
    [setSizeOverrides],
  );

  const handleLabelPropertyChange = useCallback(
    (label: string, prop: string) => {
      setLabelProperty((prev) => ({ ...prev, [label]: prop }));
    },
    [setLabelProperty],
  );

  const handleSizeByPropertyChange = useCallback(
    (label: string, prop: string) => {
      setSizeByProperty((prev) => ({ ...prev, [label]: prop }));
    },
    [setSizeByProperty],
  );

  const handleSizeMultiplierChange = useCallback(
    (label: string, multiplier: number) => {
      setSizeMultiplier((prev) => ({ ...prev, [label]: multiplier }));
    },
    [setSizeMultiplier],
  );

  const handleRelLineChange = useCallback(
    (type: string, override: RelLineOverride) => {
      setRelLineOverrides((prev) => ({ ...prev, [type]: override }));
    },
    [setRelLineOverrides],
  );

  const handleSaveEdgeAlias = useCallback(
    async (relId: number, cqlAlias: string, gqlAlias: string) => {
      const rel = adminRels.find((r) => r.id === relId);
      if (!rel) return null;
      const tableRefOf = (id: number) => {
        const table = tables.find((t) => t.id === id);
        if (!table) throw new Error(`table ${id} of relationship ${rel.id} is not registered`);
        return tableRef(table);
      };
      const result = await upsertRelationship(
        {
          id: String(rel.id),
          sourceTableId: tableRefOf(rel.sourceTableId),
          targetTableId: rel.targetTableId != null ? tableRefOf(rel.targetTableId) : "",
          sourceColumn: rel.sourceColumn,
          targetColumn: rel.targetColumn ?? "",
          cardinality: rel.cardinality,
          materialize: rel.materialize,
          refreshInterval: rel.refreshInterval,
          targetFunctionName: rel.targetFunctionName,
          functionArg: rel.functionArg,
          alias: cqlAlias || null,
          graphqlAlias: gqlAlias || null,
        },
        false, // its aliases changed: an update
      );
      // A refusal (a reserved word, an alias in use) is said, not taken for a save.
      if (!result.success) return result.message;
      await refetchRelationships();
      return null;
    },
    [adminRels, tables, upsertRelationship, refetchRelationships],
  );

  const visibleNodeLabels = inSelectedDomains(schemaNodeLabels, checkedDomains);

  const visibleLabelSet = new Set(
    visibleNodeLabels.map((n) =>
      n.domainLabel ? `${n.domainLabel}:${n.tableLabel}` : n.tableLabel,
    ),
  );
  const visibleSchemaRels =
    checkedDomains.size === 0
      ? schemaRels
      : schemaRels.filter((r) => visibleLabelSet.has(r.source) && visibleLabelSet.has(r.target));

  const cypherSchema: CypherSchema = {
    labels: visibleNodeLabels
      .flatMap((n) =>
        n.domainLabel
          ? [`${n.domainLabel}:${n.tableLabel}`, n.domainLabel, n.tableLabel]
          : [n.tableLabel],
      )
      .filter((v, i, a) => a.indexOf(v) === i),
    relationshipTypes: visibleSchemaRels.map((r) => r.type),
    propertyKeys: [
      ...new Set(
        visibleNodeLabels
          .flatMap((n) => [...n.properties, ...n.nativeFilterColumns.map((c) => c.name)])
          .concat(visibleSchemaRels.flatMap((r) => r.properties)),
      ),
    ],
  };

  const handleHistorySelect = useCallback((q: string) => setHistoryQuery(q), []);

  // REQ-2135: a SPARQL vocabulary pill starts a new frame, as a Cypher label pill does; a prefix or
  // a domain has no query of its own, so it declares its PREFIX in the bar (pickedQuery).
  const handleVocabularyPick = useCallback(
    (pick: VocabularyPick) => {
      if (!vocabulary) return;
      const named = { ...vocabulary, prefixes };
      if (pick.kind !== "prefix") {
        runQuery(pillQuery(pick, named));
        return;
      }
      const next = pickedQuery(graphState.currentQuery, pick, named);
      graphState.currentQuery = next;
      saveGraphState(graphState);
      setHistoryQuery(next);
    },
    [vocabulary, prefixes, graphState, runQuery],
  );
  const handleDomainClick = useCallback(
    (domainId: string) => {
      runQuery(`MATCH (n:${domainId}) RETURN n LIMIT 25`);
    },
    [runQuery],
  );
  const handleLabelClick = useCallback(
    (compoundLabel: string) => {
      if (compoundLabel === "*") {
        // REQ-2376: every label the view draws, named; the chip is disabled when there is none.
        const all = allNodesQuery(visibleNodeLabels);
        if (all === null) throw new Error("the view draws no label for the * chip to match");
        runQuery(all);
        return;
      }
      const node = schemaNodeLabels.find((n) => {
        const cl = n.domainLabel ? `${n.domainLabel}:${n.tableLabel}` : n.tableLabel;
        return cl === compoundLabel || n.domainLabel === compoundLabel;
      });
      if (node && node.nativeFilterColumns.length > 0) {
        setNfModal({
          label: node.tableLabel,
          filterColumns: node.nativeFilterColumns,
          onConfirm: (params) => {
            setNfModal(null);
            const clauses = nativeFilterClauses("n", node.nativeFilterColumns, params);
            const whereStr = clauses.length > 0 ? ` WHERE ${clauses.join(" AND ")}` : "";
            runQuery(`MATCH (n:${compoundLabel})${whereStr} RETURN n LIMIT 25`);
          },
        });
      } else {
        runQuery(`MATCH (n:${compoundLabel}) RETURN n LIMIT 25`);
      }
    },
    [runQuery, schemaNodeLabels, visibleNodeLabels],
  );

  const handleRelClick = useCallback(
    (type: string) => {
      // REQ-2376: each relationship by its type and its ends' labels, from what the view draws;
      // a chip with none is disabled.
      const q =
        type === "*"
          ? allRelsQuery(visibleNodeLabels, visibleSchemaRels)
          : relTypeQuery(type, visibleNodeLabels, visibleSchemaRels);
      if (q === null) throw new Error(`the view draws no relationship for the ${type} chip`);
      runQuery(q);
    },
    [runQuery, visibleNodeLabels, visibleSchemaRels],
  );

  const handlePropertyKeyClick = useCallback(
    (key: string) => {
      // REQ-2376: each label and relationship the view draws that holds the key, named; a key
      // none holds has no chip to click.
      const q = propertyKeyQuery(key, visibleNodeLabels, visibleSchemaRels);
      if (q === null) throw new Error(`the view draws nothing holding the property ${key}`);
      runQuery(q);
    },
    [runQuery, visibleNodeLabels, visibleSchemaRels],
  );

  const handleNfConfirm = useCallback(
    (params: Record<string, string>) => {
      nfModal?.onConfirm(params);
    },
    [nfModal],
  );

  return (
    <ExploreShell testId={sparql ? "sparql-page" : "graph-page"} className="graph-page">
      {nfModal && (
        <NativeFilterModal
          label={nfModal.label}
          filterColumns={nfModal.filterColumns}
          onConfirm={handleNfConfirm}
          onCancel={() => setNfModal(null)}
        />
      )}
      {showExportModal && (
        <GraphExportModal
          sparql={sparql}
          frames={frames}
          effective={effectiveDataRef.current}
          roleHeader={roleHeaderValue}
          prefixes={prefixes}
          onClose={() => setShowExportModal(false)}
        />
      )}
      <Sidebar
        schemaNodeLabels={visibleNodeLabels}
        schemaRels={visibleSchemaRels}
        schemaLoading={schemaLoading}
        schemaError={schemaError}
        history={history}
        colorOverrides={colorOverrides}
        sizeOverrides={sizeOverrides}
        labelProperty={labelProperty}
        sizeByProperty={sizeByProperty}
        sizeMultiplier={sizeMultiplier}
        relLineOverrides={relLineOverrides}
        relationships={sparql ? [] : adminRels}
        onHistorySelect={handleHistorySelect}
        favorites={favorites}
        onFavoriteSelect={(q) => setHistoryQuery(q)}
        onFavoriteDelete={handleFavoriteDelete}
        onFavoriteRun={(q) => {
          setHistoryQuery(q);
          runQuery(q);
        }}
        onFavoriteRename={(id, name) =>
          setFavorites((prev) => prev.map((f) => (f.id === id ? { ...f, label: name } : f)))
        }
        onLabelClick={handleLabelClick}
        onDomainClick={handleDomainClick}
        onRelClick={handleRelClick}
        onColorChange={handleColorChange}
        onSizeChange={handleSizeChange}
        onLabelPropertyChange={handleLabelPropertyChange}
        onSizeByPropertyChange={handleSizeByPropertyChange}
        onSizeMultiplierChange={handleSizeMultiplierChange}
        onRelLineChange={handleRelLineChange}
        numericPropsByLabel={numericPropsByLabel}
        onExport={() => setShowExportModal(true)}
        exportLabel={t(sparql ? "graphSidebar.tabExportSparql" : "graphSidebar.tabExport")}
        width={sidebarWidth}
        onWidthChange={setSidebarWidth}
        highlightedLabel={activeLabel}
        propertyKeys={cypherSchema.propertyKeys}
        onPropertyKeyClick={handlePropertyKeyClick}
        counts={counts}
        countsError={countsError}
        maxNodes={maxNodes}
        onMaxNodesChange={setMaxNodes}
        session={
          sparql ? undefined : (
            <SessionPills
              roleHeader={roleHeaderValue}
              changed={sessionChanges}
              onLabelClick={handleLabelClick}
              onRelClick={handleRelClick}
            />
          )
        }
        vocabulary={
          sparql
            ? (openClassMenu, openRelMenu) => (
                <SparqlVocabularyPanel
                  vocabulary={vocabulary}
                  prefixes={prefixes}
                  error={vocabularyError}
                  onPick={handleVocabularyPick}
                  colorOverrides={colorOverrides}
                  checkedDomains={checkedDomains}
                  onClassMenu={openClassMenu}
                  onRelMenu={openRelMenu}
                />
              )
            : undefined
        }
      />

      <ExploreMain className="graph-content">
        <QueryBar
          head={
            sparql &&
            vocabulary && (
              <SparqlEndpointBar
                base={vocabulary.base}
                prefixes={prefixes}
                edits={prefixEdits}
                onEdit={setPrefixEdits}
              />
            )
          }
          onRun={runQuery}
          running={frames.some((f) => f.status === "loading")}
          onStop={stopAll}
          initialQuery={historyQuery ?? graphState.currentQuery}
          onQueryChange={(q) => {
            graphState.currentQuery = q;
            saveGraphState(graphState);
          }}
          cypherSchema={schemaLoading ? undefined : cypherSchema}
          autoImpute={autoImpute}
          onToggleAutoImpute={() => setAutoImpute((v) => !v)}
          language={language}
          key={historyQuery ?? "initial"}
        />

        {/* REQ-2010: the status of the last forwarded query's frame, which a demo tour step waits
            on until it is done. */}
        <ResultPanel testId={sparql ? "sparql-results" : "cypher-results"}>
          <div
            className="graph-stream"
            data-handoff-status={frames.find((f) => f.id === handoffFrameId)?.status}
          >
            {noQuery && <NoQueryMessage testId="graph-no-query" />}
            {frames.length === 0 && !noQuery && <GraphStreamEmpty sparql={sparql} />}
            {[...frames]
              .sort((a, b) => (b.pinned ? 1 : 0) - (a.pinned ? 1 : 0))
              .map((frame) => (
                <GraphFrame
                  key={frame.id}
                  frame={frame}
                  requestedView={frameViews[frame.id]}
                  onClose={closeFrame}
                  onRerun={rerunFrame}
                  onStop={stopFrame}
                  // A drop, an expansion and an exclusion write Cypher against the model's labels and
                  // relationships; a SPARQL drop edits its query, its expansion merges a DESCRIBE.
                  onTableDrop={sparql ? undefined : onTableDrop}
                  onDomainDrop={sparql ? undefined : onDomainDrop}
                  onSparqlDrop={sparql ? onSparqlDrop : undefined}
                  onNodePath={sparql ? undefined : (a, b) => onNodePath(frame.id, a, b)}
                  colorOverrides={colorOverrides}
                  sizeOverrides={sizeOverrides}
                  labelProperty={labelProperty}
                  sizeByProperty={sizeByProperty}
                  sizeMultiplier={sizeMultiplier}
                  relLineOverrides={relLineOverrides}
                  onColorChange={handleColorChange}
                  pkMap={pkMap}
                  labelToTableLabel={labelToTableLabel}
                  labelToTableId={labelToTableId}
                  relationships={sparql ? [] : adminRels}
                  graphRelationships={sparql ? [] : graphRels}
                  schemaRels={sparql ? [] : schemaRels}
                  parameterized={parameterized}
                  pathScope={pathScope}
                  autoImpute={autoImpute}
                  language={language}
                  sparqlPrefixes={sparql ? framePrefixes : undefined}
                  classProperties={sparql ? classProperties : undefined}
                  onExpandResource={sparql ? expandResource : undefined}
                  onDescribeResource={sparql ? describeResource : undefined}
                  onDescribeResources={sparql ? describeResources : undefined}
                  onSaveEdgeAlias={handleSaveEdgeAlias}
                  onSelectedLabelChange={setActiveLabel}
                  onEffectiveDataChange={onEffectiveDataChange}
                  onAddFavorite={handleAddFavorite}
                  isFavorited={isFavorited}
                  onPin={handlePin}
                  onStatement={showStatement}
                />
              ))}
          </div>
        </ResultPanel>
      </ExploreMain>
    </ExploreShell>
  );
}
