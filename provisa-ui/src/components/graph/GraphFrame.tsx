// Copyright (c) 2026 Kenneth Stott
// Canary: c3bc1ca0-9ecf-4cce-8fe5-d998ed968e53
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

/* eslint-disable react-hooks/refs --
   Latest-value refs mirror props/state for stable event-handler closures, and
   prev-value refs gate documented render-phase setState on prop change. These
   ref reads/writes during render are intentional throughout this module. */

import { useRef, useEffect, useState, useCallback, useMemo } from "react";
import { ActionIcon, Input, Menu, useComputedColorScheme } from "@mantine/core";
import { Select } from "../Select";
import { useTranslation } from "react-i18next";
import type { Relationship } from "../../types/admin";
import { injectExclusion } from "./graph-model";
import type { GNode, GEdge, GraphStats, RelLineOverride, FrameData } from "./graph-model";
import type { FrameView } from "./graph-model";
import type { SchemaRel } from "./graph-schema-types";
import type { PathScope } from "./dropPath";
import { useRequestedView } from "./use-requested-view";
import { useColumnWidths } from "./use-column-widths";
import CodeMirror from "@uiw/react-codemirror";
import * as _neo4jCypherMod from "@neo4j-cypher/codemirror";
import "@neo4j-cypher/codemirror/css/cypher-codemirror.css";
const { getCypherLanguageExtensions: _getGFCypherExts, cypherLinter: _gfCypherLinter } =
  _neo4jCypherMod as unknown as {
    getCypherLanguageExtensions: (opts: { cypherLanguage: boolean }) => Extension[];
    cypherLinter: (...args: unknown[]) => Extension;
  };
const _gfCypherLangExts = _getGFCypherExts({ cypherLanguage: true });
import { json as jsonLang } from "@codemirror/lang-json";
import { sparqlLanguage } from "./sparqlLanguage";
import { SparqlDrawControls } from "./SparqlDrawControls";
import { useSparqlDraw } from "./useSparqlDraw";
import { oneDark } from "@codemirror/theme-one-dark";
import { EditorView, keymap } from "@codemirror/view";
import { Prec } from "@codemirror/state";
import type { Extension } from "@codemirror/state";
import { createPortal } from "react-dom";
import type { CyInstance } from "./cytoscape-types";
import type { ClusterLevel } from "./graph-clusters";
import { downloadBlob, toCSV } from "./graph-export";
import { GraphCanvas, GraphCutNote } from "./GraphCanvas";
import type { CanvasHighlight } from "./canvas/canvas-types";
import { GraphStatsPanel } from "./GraphStatsModal";
import { Inspector } from "./Inspector";
import { TableView, JsonCopyButton } from "./TableView";
import { HOVER_BAR_HOST } from "../HoverBar";
import { settingKey, useLocalStorage, type GraphLanguage } from "./graph-persistence";
import { useOverlayNavigation, type OverlayMap } from "./frame/use-overlay-navigation";
import { useFrameDerivedData } from "./frame/use-frame-derived-data";
import { frameCode, frameMetaText } from "./frame/frame-meta";
import { useAutoImpute } from "./frame/use-auto-impute";
import { useSparqlExpansion } from "./frame/use-sparql-expansion";
import { useSparqlNodeProperties } from "./frame/use-sparql-node-properties";
import { useSparqlStyledProperties } from "./frame/use-sparql-styled-properties";
import { groupOptions, type ClassProperties } from "./frame/frame-meta";
import {
  GraphViewIcon,
  TableViewIcon,
  JsonViewIcon,
  StatsViewIcon,
  CodeViewIcon,
  ExpandModalIcon,
  CollapseModalIcon,
  CollapseQueryIcon,
  ExpandQueryIcon,
  PushPinIcon,
} from "./GraphIcons";
import { useRequiredFields } from "../form/useRequiredFields";
import { StopButton } from "../StopButton";
import { Tip } from "../Tip";
import { ResultRedirectNotice } from "../ResultRedirectNotice";
import {
  FrameDropNotices,
  FrameError,
  FrameQueryActions,
  FrameRunning,
  FrameStopped,
  FrameStatementTabs,
} from "./FrameParts";
import { nodeAtPoint } from "./canvas/canvas-helpers";
import type { DropNode, SparqlDrop } from "./sparqlDrop";
import { useFrameDrop } from "./frame/use-frame-drop";

// ── Frame component ───────────────────────────────────────────────────────────
interface GraphFrameProps {
  frame: FrameData;
  /** A view a navigation asked for this frame: its group-by, collapse and layout. */
  requestedView?: FrameView;
  onClose: (id: string) => void;
  onRerun: (id: string, query: string) => void;
  /** Stop the frame's running query. */
  onStop?: (id: string) => void;
  onTableDrop?: (frameId: string, compoundLabel: string) => void;
  onDomainDrop?: (frameId: string, domainLabel: string) => void;
  onRelationshipDrop?: (frameId: string, type: string) => void;
  /** A vocabulary pill dropped on a SPARQL frame, on the node of its drawing it landed on, if any. */
  onSparqlDrop?: (frameId: string, drop: SparqlDrop, on: DropNode | null) => void;
  /** A node dragged onto another of a Cypher drawing: the paths between the two. */
  onNodePath?: (from: GNode, to: GNode) => void;
  colorOverrides: Record<string, string>;
  sizeOverrides: Record<string, number>;
  labelProperty: Record<string, string>;
  sizeByProperty: Record<string, string>;
  sizeMultiplier: Record<string, number>;
  relLineOverrides: Record<string, RelLineOverride>;
  onColorChange: (label: string, color: string) => void;
  pkMap: Record<string, string[]>;
  labelToTableLabel: Record<string, string>;
  /** Each node label's registered table, which the inspector links a node to. */
  labelToTableId: Record<string, number>;
  relationships?: Relationship[];
  // Full relationship set (including meta:%-prefixed system relationships, e.g. HAS_TABLE_COLUMNS)
  // for graph traversal — expand/collapse affordances and exclude-node query rewriting need to see
  // these edges even though `relationships` (admin-editable set) excludes them. Falls back to
  // `relationships` when omitted so existing callers keep working.
  graphRelationships?: Relationship[];
  /** The acting role's relationship types (/data/graph-schema): what a query this frame writes to
   * expand a node names (REQ-1586). */
  schemaRels: SchemaRel[];
  /** The labels no expansion reaches: their tables take arguments to read (REQ-2135). */
  parameterized: ReadonlySet<string>;
  /** Where Show children and Show parents may reach: the selected domains (REQ-2135). */
  pathScope: PathScope;
  autoImpute?: boolean;
  onSaveEdgeAlias?: (relId: number, cqlAlias: string, gqlAlias: string) => Promise<string | null>;
  onSelectedLabelChange?: (label: string | null) => void;
  onAddFavorite?: (query: string) => void;
  isFavorited?: (query: string) => boolean;
  /** Whether the star can act: false until the favorites are read, and while one is saved. */
  favoriteReady?: boolean;
  onPin?: (id: string) => void;
  /** Show the frame's ``index``th statement's result, of a query holding several. */
  onStatement?: (id: string, index: number) => void;
  onEffectiveDataChange?: (
    frameId: string,
    nodes: Map<string, GNode>,
    edges: Map<string, GEdge>,
  ) => void;
  /** The frame's query language (REQ-2135): its header's highlighting, and whether auto-impute,
   *  which rewrites a Cypher query, is offered. */
  language?: GraphLanguage;
  /** The prefixes a SPARQL frame's terms show by. */
  sparqlPrefixes?: Record<string, string>;
  /** Merge what the model says of a resource into a SPARQL frame. ``toggle`` takes an expansion
   *  back where there is one; a drag only ever adds. */
  onExpandResource?: (frameId: string, iri: string, toggle: boolean) => void;
  /** Ask the model, once, for the properties of a SPARQL node that was selected and holds none. */
  onDescribeResource?: (frameId: string, iri: string) => void;
  /** Ask the model, once each, for the properties of SPARQL nodes a caption or a size reads. */
  onDescribeResources?: (frameId: string, iris: string[]) => void;
  /** What each SPARQL class has, by its nodes' label: offered to group by before they are read. */
  classProperties?: Record<string, ClassProperties>;
}

export function GraphFrame({
  frame: answered,
  requestedView,
  onClose,
  onRerun,
  onStop,
  onTableDrop,
  onDomainDrop,
  onRelationshipDrop,
  onSparqlDrop,
  onNodePath,
  colorOverrides,
  sizeOverrides,
  labelProperty,
  sizeByProperty,
  sizeMultiplier,
  relLineOverrides,
  onColorChange,
  pkMap,
  labelToTableLabel,
  labelToTableId,
  relationships,
  graphRelationships = relationships,
  schemaRels,
  parameterized,
  pathScope,
  autoImpute: autoImputeProp = false,
  onSaveEdgeAlias,
  onSelectedLabelChange,
  onAddFavorite,
  isFavorited,
  favoriteReady = false,
  onPin,
  onStatement,
  onEffectiveDataChange,
  language = "cypher",
  sparqlPrefixes,
  onExpandResource,
  onDescribeResource,
  onDescribeResources,
  classProperties,
}: GraphFrameProps) {
  const { t } = useTranslation();
  const sparqlDraw = useSparqlDraw(answered, sparqlPrefixes);
  const frame = sparqlDraw.frame;
  const sparql = language === "sparql";
  // The editors sit inside the app chrome, so they follow the app's scheme rather than staying
  // dark on a light page. undefined = CodeMirror's own light theme.
  const cmTheme = useComputedColorScheme("light") === "dark" ? oneDark : undefined;
  const [view, setView] = useState<"graph" | "table" | "json" | "graphstats" | "code">("graph");
  const [selected, setSelectedRaw] = useState<
    { kind: "node"; data: GNode; graphStats?: GraphStats } | { kind: "edge"; data: GEdge } | null
  >(null);
  const [inspectorVisible, setInspectorVisible] = useState(true);
  const [highlight, setHighlight] = useState<CanvasHighlight | null>(null); // an Overview pill's
  const setSelected = useCallback(
    (
      s:
        | { kind: "node"; data: GNode; graphStats?: GraphStats }
        | { kind: "edge"; data: GEdge }
        | null,
    ) => {
      setSelectedRaw(s);
      if (s !== null) setInspectorVisible(true);
      onSelectedLabelChange?.(s?.kind === "node" ? s.data.label : null);
    },
    [onSelectedLabelChange],
  );
  const [collapsed, setCollapsed] = useState(false);
  const [expanded, setExpanded] = useState(false);
  const [modalHeaderHeight, setModalHeaderHeight] = useState(44);
  const [inspectorWidth, setInspectorWidth] = useState(260);
  const [graphAreaHeight, setGraphAreaHeight] = useState(460);
  const [editQuery, setEditQuery] = useState(frame.query);
  const editQueryRef = useRef(editQuery);
  editQueryRef.current = editQuery;
  const [queryFocused, setQueryFocused] = useState(false);
  const editorViewRef = useRef<import("@codemirror/view").EditorView | null>(null);
  const pendingFocusRef = useRef(false);
  // justOpenedRef: true from the moment the user clicks the collapsed display until the
  // CodeMirror view confirms focus (focusChanged && hasFocus).  While true, suppress
  // the onUpdate blur→collapse path so that headless/background windows (where
  // document.hasFocus() is false and view.focus() has no effect) don't immediately
  // re-collapse the editor before the test can observe it.
  const justOpenedRef = useRef(false);
  const openQueryEditor = () => {
    justOpenedRef.current = true;
    setQueryFocused(true);
    pendingFocusRef.current = true;
  };
  // REQ-1968: an emptied query never disables the star; its press marks the query and refuses.
  const required = useRequiredFields({ query: editQuery });
  const starQuery = (star: (query: string) => void, isModal: boolean) => {
    if (required.validate()) star(editQuery.trim());
    else if (isModal || queryFocused) editorViewRef.current?.focus();
    else openQueryEditor();
  };
  /* eslint-disable react-hooks/set-state-in-effect -- sync the editable query buffer to the frame.query prop when the frame is re-run or replaced externally */
  useEffect(() => {
    setEditQuery(frame.query);
  }, [frame.query]);
  /* eslint-enable react-hooks/set-state-in-effect */
  const [overlayData, setOverlayData] = useState<OverlayMap>(new Map());
  useEffect(() => {
    if (typeof window !== "undefined")
      (window as unknown as Record<string, unknown>).__overlayData = overlayData;
  }, [overlayData]);
  const [autoImpute, setAutoImpute] = useState(autoImputeProp);
  const handleRerun = useCallback(
    (id: string, query: string) => {
      setOverlayData(new Map());
      onRerun(id, query);
    },
    [onRerun],
  );
  const [showDlMenu, setShowDlMenu] = useState(false);
  const [clusterLevel, setClusterLevel] = useLocalStorage<ClusterLevel>(
    `provisa.graph.clusterLevel.${frame.id}`,
    "none",
  );
  const canvasView = useRequestedView(requestedView, setClusterLevel);
  const [tableWrap, setTableWrap] = useLocalStorage<boolean>(
    settingKey(language, "tableWrap"),
    false,
  );
  const [tableColWidths, setTableColWidths] = useColumnWidths(frame.columns);
  const canvasCyRef = useRef<CyInstance | null>(null);
  const inspWidthRef = useRef(inspectorWidth);
  inspWidthRef.current = inspectorWidth;
  const graphAreaHeightRef = useRef(graphAreaHeight);
  graphAreaHeightRef.current = graphAreaHeight;

  const {
    handleToggleChildren,
    handleToggleChildrenCircular,
    handleToggleChildrenBatch,
    handleToggleParents,
    handleToggleParentsCircular,
    handleToggleParentsBatch,
  } = useOverlayNavigation({
    overlayData,
    setOverlayData,
    frameNodes: frame.nodes,
    schemaRels,
    parameterized,
    pathScope,
  });

  const handleExcludeNode = useCallback(
    (nodeKeys: string[]) => {
      // Chain exclusions across all selected nodes, then only update query text.
      // Nodes are already removed from canvas by the caller — no relayout or overlay reset needed.
      let currentQuery = editQueryRef.current;
      for (const nodeKey of nodeKeys) {
        const gNode = frame.nodes.get(nodeKey);
        if (!gNode) continue;
        const nodeId = String(gNode.id);
        const pkCols = pkMap[gNode.label] ?? [];
        const pkCol = pkCols[0] ?? null;
        const pkValue = pkCol ? gNode.properties[pkCol] : undefined;
        const newQuery = injectExclusion(
          currentQuery,
          gNode.tableLabel,
          nodeId,
          pkCol,
          pkValue,
          graphRelationships,
        );
        if (newQuery) currentQuery = newQuery;
      }
      if (currentQuery !== editQueryRef.current) {
        setEditQuery(currentQuery);
      }
    },
    [frame.nodes, pkMap, graphRelationships],
  );

  const handleResizeStart = useCallback((e: React.MouseEvent) => {
    e.preventDefault();
    const startX = e.clientX;
    const startW = inspWidthRef.current;
    const onMove = (me: MouseEvent) => {
      setInspectorWidth(Math.max(160, Math.min(480, startW + (startX - me.clientX))));
    };
    const onUp = () => {
      window.removeEventListener("mousemove", onMove);
      window.removeEventListener("mouseup", onUp);
    };
    window.addEventListener("mousemove", onMove);
    window.addEventListener("mouseup", onUp);
  }, []);

  const handleFrameResizeStart = useCallback((e: React.MouseEvent) => {
    e.preventDefault();
    const startY = e.clientY;
    const startH = graphAreaHeightRef.current;
    const onMove = (me: MouseEvent) => {
      setGraphAreaHeight(Math.max(150, Math.min(1200, startH + (me.clientY - startY))));
    };
    const onUp = () => {
      window.removeEventListener("mousemove", onMove);
      window.removeEventListener("mouseup", onUp);
    };
    window.addEventListener("mousemove", onMove);
    window.addEventListener("mouseup", onUp);
  }, []);

  const {
    overlayNodes,
    overlayEdges,
    augmentedNodes,
    overviewData,
    showingChildrenNatural,
    showingChildrenCircular,
    showingParents,
    showingParentsCircular,
  } = useFrameDerivedData(frame, overlayData);

  useEffect(() => {
    if (!onEffectiveDataChange) return;
    const allNodes =
      overlayNodes.size > 0 ? new Map([...augmentedNodes, ...overlayNodes]) : augmentedNodes;
    const allEdges =
      overlayEdges.size > 0 ? new Map([...frame.edges, ...overlayEdges]) : frame.edges;
    onEffectiveDataChange(frame.id, allNodes, allEdges);
  }, [frame.id, augmentedNodes, frame.edges, overlayNodes, overlayEdges, onEffectiveDataChange]);

  const unreadRels = useAutoImpute(frame, autoImpute && language === "cypher", setOverlayData);

  const { inspected, describeError } = useSparqlNodeProperties(frame, selected, onDescribeResource);
  useSparqlStyledProperties(
    frame.id,
    frame.sparqlDescribed,
    augmentedNodes,
    labelProperty,
    sizeByProperty,
    onDescribeResources,
    clusterLevel,
    classProperties,
  );
  const { expandedNodes, expandNode } = useSparqlExpansion(frame, augmentedNodes, onExpandResource);

  const hasGraph = frame.nodes.size > 0 || frame.edges.size > 0;

  const groups = useMemo(
    () => groupOptions(augmentedNodes, classProperties),
    [augmentedNodes, classProperties],
  );
  const groupableAttrs = useMemo(() => groups.map((g) => g.value), [groups]);
  const activeView: "graph" | "table" | "json" | "graphstats" | "code" = hasGraph
    ? view
    : view === "json"
      ? "json"
      : view === "graphstats"
        ? "graphstats"
        : view === "code"
          ? "code"
          : "table";

  /** The resource of a drawing's node at a point of the page; null off its graph or off a node. */
  const droppedOnNode = (x: number, y: number): DropNode | null => {
    const cy = canvasCyRef.current;
    const node = activeView === "graph" && cy ? nodeAtPoint(cy, x, y) : null;
    const iri = node?.properties.iri;
    return node && typeof iri === "string" ? { iri, label: node.label } : null;
  };

  const { dragOver, dropTarget } = useFrameDrop({
    frameId: frame.id,
    onTableDrop,
    onDomainDrop,
    onRelationshipDrop,
    onSparqlDrop,
    nodeAt: droppedOnNode,
  });

  const renderHeader = (isModal: boolean) => (
    <div className="gf-header">
      <div className="gf-query-editor-wrap">
        <Input.Wrapper {...required.field("query")}>
          <div className={`gf-query-box ${HOVER_BAR_HOST}`}>
            {!queryFocused && !isModal && (
              <Tip text={editQuery}>
                <div className="gf-header-query-collapsed" onClick={openQueryEditor}>
                  {editQuery.replace(/\s*\n\s*/g, " ")}
                </div>
              </Tip>
            )}
            {(queryFocused || isModal) && (
              <CodeMirror
                className="gf-header-query-input"
                value={editQuery}
                theme={cmTheme}
                minHeight="var(--hover-bar-line)"
                extensions={[
                  ...(language === "sparql"
                    ? [sparqlLanguage]
                    : [..._gfCypherLangExts, _gfCypherLinter({ showErrors: false })]),
                  EditorView.lineWrapping,
                  Prec.highest(
                    keymap.of([
                      {
                        key: "Enter",
                        run: () => {
                          handleRerun(frame.id, editQuery.trim());
                          return true;
                        },
                      },
                    ]),
                  ),
                ]}
                onChange={(val) => setEditQuery(val)}
                onCreateEditor={(view) => {
                  editorViewRef.current = view;
                  if (pendingFocusRef.current) {
                    pendingFocusRef.current = false;
                    view.focus();
                  }
                }}
                onUpdate={(vu) => {
                  if (vu.docChanged) vu.view.requestMeasure();
                  if (vu.focusChanged) {
                    if (vu.view.hasFocus) {
                      justOpenedRef.current = false;
                    } else if (!justOpenedRef.current) {
                      setQueryFocused(false);
                    }
                  }
                }}
                basicSetup={{ lineNumbers: false, foldGutter: false, highlightActiveLine: false }}
              />
            )}
            <FrameQueryActions
              query={editQuery}
              onDelete={isModal ? undefined : () => onClose(frame.id)}
            />
          </div>
        </Input.Wrapper>
      </div>
      <div className="gf-header-right">
        <div className="gf-header-top">
          <div className="gf-header-meta">
            {frame.status === "loading" && (
              <span className="gf-loading">{t("graphFrame.running")}</span>
            )}
            {frame.status === "loading" && onStop && (
              <StopButton
                onClick={() => onStop(frame.id)}
                tip={t("common.stopQuery")}
                testId="graph-frame-stop-btn"
              />
            )}
            {frame.status === "stopped" && (
              <span className="gf-meta-text">{t("common.stopped")}</span>
            )}
            {frame.status === "done" && (
              <span className="gf-meta-text">{frameMetaText(frame, t)}</span>
            )}
            {frame.status === "error" && (
              <span className="gf-meta-error">{t("graphFrame.error")}</span>
            )}
          </div>
          {!isModal && (
            <Tip text={t("graphFrame.enlarge")} named>
              <ActionIcon
                variant="subtle"
                className="gf-icon-btn"
                onClick={() => {
                  setExpanded(true);
                  setQueryFocused(true);
                }}
                aria-label={t("graphFrame.enlarge")}
                data-testid="graph-frame-expand-btn"
              >
                <ExpandModalIcon size={14} />
              </ActionIcon>
            </Tip>
          )}
          {isModal && (
            <Tip text={t("graphFrame.exitFullScreen")} named>
              <ActionIcon
                variant="subtle"
                className="gf-icon-btn"
                onClick={() => setExpanded(false)}
                aria-label={t("graphFrame.exitFullScreen")}
                data-testid="graph-frame-exit-fullscreen-btn"
              >
                <CollapseModalIcon size={14} />
              </ActionIcon>
            </Tip>
          )}
          {!isModal && (
            <Tip text={collapsed ? t("graphFrame.expand") : t("graphFrame.collapse")} named>
              <ActionIcon
                variant="subtle"
                className="gf-icon-btn"
                onClick={() => setCollapsed((c) => !c)}
                aria-label={collapsed ? t("graphFrame.expand") : t("graphFrame.collapse")}
                data-testid="graph-frame-collapse-btn"
              >
                {collapsed ? <ExpandQueryIcon size={14} /> : <CollapseQueryIcon size={14} />}
              </ActionIcon>
            </Tip>
          )}
          {!isModal && onPin && (
            <Tip text={frame.pinned ? t("graphFrame.unpinHint") : t("graphFrame.pinToTop")} named>
              <ActionIcon
                variant="subtle"
                className={`gf-icon-btn${frame.pinned ? " gf-icon-btn--on" : ""}`}
                onClick={() => onPin(frame.id)}
                aria-label={frame.pinned ? t("graphFrame.unpinHint") : t("graphFrame.pinToTop")}
                aria-current={frame.pinned ? "true" : undefined}
                data-testid="graph-frame-pin-btn"
              >
                <PushPinIcon size={14} />
              </ActionIcon>
            </Tip>
          )}
          {!isModal && (
            <Tip text={t("graphFrame.close")} named>
              <ActionIcon
                variant="subtle"
                className="gf-icon-btn"
                onClick={() => onClose(frame.id)}
                aria-label={t("graphFrame.close")}
                data-testid="graph-frame-close-btn"
              >
                <span aria-hidden="true">✕</span>
              </ActionIcon>
            </Tip>
          )}
        </div>
        <div className="gf-header-actions">
          <Tip text={t("graphFrame.run")} named>
            <ActionIcon
              variant="subtle"
              className="gf-run-inline-btn"
              onClick={() => handleRerun(frame.id, editQuery.trim())}
              aria-label={t("graphFrame.run")}
              data-changes="true"
              data-testid="graph-frame-run-btn"
            >
              <span aria-hidden="true">▶</span>
            </ActionIcon>
          </Tip>
          {onAddFavorite && (
            <Tip
              text={
                isFavorited?.(editQuery.trim())
                  ? t("graphFrame.removeFromFavorites")
                  : t("graphFrame.addToFavorites")
              }
              named
            >
              <ActionIcon
                data-changes="true"
                variant="subtle"
                className={`gf-icon-btn${isFavorited?.(editQuery.trim()) ? " gf-icon-btn--on" : ""}`}
                aria-label={
                  isFavorited?.(editQuery.trim())
                    ? t("graphFrame.removeFromFavorites")
                    : t("graphFrame.addToFavorites")
                }
                aria-current={isFavorited?.(editQuery.trim()) ? "true" : undefined}
                disabled={!favoriteReady}
                onClick={() => starQuery(onAddFavorite, isModal)}
                data-testid="graph-frame-favorite-btn"
              >
                <span aria-hidden="true">★</span>
              </ActionIcon>
            </Tip>
          )}
          {hasGraph && frame.status === "done" && language === "cypher" && (
            <Tip
              text={autoImpute ? t("graphFrame.autoImputeOn") : t("graphFrame.autoImputeOff")}
              named
            >
              <ActionIcon
                variant="subtle"
                className={`gf-run-inline-btn${autoImpute ? " gf-run-inline-btn--on" : ""}`}
                onClick={() => setAutoImpute((v) => !v)}
                aria-label={
                  autoImpute ? t("graphFrame.autoImputeOn") : t("graphFrame.autoImputeOff")
                }
                aria-current={autoImpute ? "true" : undefined}
                data-testid="graph-frame-auto-impute-btn"
              >
                <span aria-hidden="true">⊕</span>
              </ActionIcon>
            </Tip>
          )}
          {/* REQ-392: a relationship type the imputation could not read is shown, with its
              reason, as a count the engine could not make is: "?" with the reason on its hint. */}
          {unreadRels.map(({ type, error }) => (
            <Tip key={type} text={t("graphFrame.relNotImputed", { type, error })}>
              <span className="graph-rel-badge" tabIndex={0} data-testid="graph-frame-unread-rel">
                {type}(?)
              </span>
            </Tip>
          ))}
          {hasGraph && frame.status === "done" && groupableAttrs.length > 0 && (
            <Tip text={t("graphFrame.groupTooltip")} named>
              <Select
                aria-label={t("graphFrame.groupTooltip")}
                className={`gf-attr-select${groupableAttrs.includes(clusterLevel) ? " gf-icon-btn--on" : ""}`}
                size="xs"
                placeholder={t("graphFrame.groupPlaceholder")}
                value={groupableAttrs.includes(clusterLevel) ? clusterLevel : null}
                onChange={(val) => setClusterLevel((val ?? "none") as ClusterLevel)}
                data={groups}
                clearable
                comboboxProps={{ withinPortal: true }}
                data-testid="graph-frame-group-select"
              />
            </Tip>
          )}
          {activeView === "table" && frame.rows.length > 0 && (
            <Tip text={t("graphFrame.wrapCellText")} named>
              <ActionIcon
                variant="subtle"
                className={`gf-icon-btn${tableWrap ? " gf-icon-btn--on" : ""}`}
                aria-label={t("graphFrame.wrapCellText")}
                aria-current={tableWrap ? "true" : undefined}
                onClick={() => setTableWrap((v) => !v)}
                data-testid="graph-frame-table-wrap-btn"
              >
                <span aria-hidden="true">⇌</span>
              </ActionIcon>
            </Tip>
          )}
          {/* REQ-2239: the header downloads the data only; the graph's image is on its command bar. */}
          {frame.status === "done" && frame.rows.length > 0 && (
            <div className="gf-dl-wrap">
              <Menu
                position="bottom-end"
                withinPortal
                transitionProps={{ duration: 0 }}
                opened={showDlMenu}
                onChange={setShowDlMenu}
              >
                <Menu.Target>
                  <Tip text={t("graphFrame.download")} named>
                    <ActionIcon
                      variant="subtle"
                      className="gf-icon-btn"
                      aria-label={t("graphFrame.download")}
                      onClick={() => setShowDlMenu((v) => !v)}
                      data-testid="graph-frame-download-btn"
                    >
                      <svg
                        width="14"
                        height="14"
                        viewBox="0 0 16 16"
                        fill="currentColor"
                        xmlns="http://www.w3.org/2000/svg"
                        aria-hidden="true"
                      >
                        <path d="M8 10.5L4.5 7h2V2h3v5h2L8 10.5z" />
                        <rect x="2" y="12" width="12" height="1.5" rx="0.75" />
                      </svg>
                    </ActionIcon>
                  </Tip>
                </Menu.Target>
                <Menu.Dropdown className="gf-dl-menu" data-testid="graph-frame-download-menu">
                  <Menu.Item
                    className="gf-dl-item"
                    data-testid="graph-frame-download-json"
                    onClick={() => {
                      const json = JSON.stringify(frame.rows, null, 2);
                      downloadBlob(new Blob([json], { type: "application/json" }), "result.json");
                      setShowDlMenu(false);
                    }}
                  >
                    {t("graphFrame.downloadJson")}
                  </Menu.Item>
                  <Menu.Item
                    className="gf-dl-item"
                    data-testid="graph-frame-download-csv"
                    onClick={() => {
                      const csv = toCSV(frame.columns, frame.rows);
                      downloadBlob(new Blob([csv], { type: "text/csv" }), "result.csv");
                      setShowDlMenu(false);
                    }}
                  >
                    {t("graphFrame.downloadCsv")}
                  </Menu.Item>
                </Menu.Dropdown>
              </Menu>
            </div>
          )}
        </div>
      </div>
    </div>
  );

  const frameBody = (
    <div className="gf-body" style={expanded ? undefined : { height: graphAreaHeight }}>
      <div className="gf-view-bar">
        {[
          {
            key: "graph" as const,
            label: t("graphFrame.viewGraph"),
            Icon: GraphViewIcon,
            // A SELECT whose rows hold triples can show them as a graph.
            show: hasGraph || frame.sparqlPairing !== undefined,
            onClick: () => {
              if (frame.sparqlPairing) sparqlDraw.setDrawSelect(true);
              setView("graph");
            },
          },
          {
            key: "table" as const,
            label: t("graphFrame.viewTable"),
            Icon: TableViewIcon,
            show: true,
            onClick: () => setView("table"),
          },
          {
            key: "json" as const,
            label: t("graphFrame.viewJson"),
            Icon: JsonViewIcon,
            show: true,
            onClick: () => setView("json"),
          },
          {
            key: "graphstats" as const,
            label: t("graphFrame.viewGraphStats"),
            Icon: StatsViewIcon,
            show: hasGraph,
            onClick: () => setView(activeView === "graphstats" ? "graph" : "graphstats"),
          },
          {
            key: "code" as const,
            label: t("graphFrame.viewCode"),
            Icon: CodeViewIcon,
            show: true,
            onClick: () => setView("code"),
          },
        ].map(
          ({ key, label, Icon, show, onClick }) =>
            show && (
              <Tip key={key} text={label} named>
                <ActionIcon
                  variant="subtle"
                  className={`gf-view-bar-btn ${activeView === key ? "active" : ""}`}
                  onClick={onClick}
                  aria-label={label}
                  aria-current={activeView === key ? "true" : undefined}
                  data-testid={`graph-frame-view-${key}-btn`}
                >
                  <Icon size={15} />
                </ActionIcon>
              </Tip>
            ),
        )}
      </div>
      <div className="gf-body-content">
        {onStatement && <FrameStatementTabs frame={frame} onStatement={onStatement} />}
        <SparqlDrawControls draw={sparqlDraw} onDrawn={() => setView("graph")} />
        {frame.status === "loading" && <FrameRunning />}
        {frame.status === "stopped" && <FrameStopped />}
        {frame.status === "error" && <FrameError frame={frame} />}
        {frame.redirect && (
          <ResultRedirectNotice className="gf-redirect" redirect={frame.redirect} />
        )}
        {frame.status !== "error" && hasGraph && (
          <div
            className="gf-graph-area"
            style={{
              flexBasis: graphAreaHeight,
              display: activeView === "graph" ? undefined : "none",
            }}
          >
            <GraphCanvas
              highlight={highlight}
              onClearHighlight={() => setHighlight(null)}
              nodes={augmentedNodes}
              edges={frame.edges}
              overlayNodes={overlayNodes}
              overlayEdges={overlayEdges}
              onSelect={setSelected}
              colorOverrides={colorOverrides}
              sizeOverrides={sizeOverrides}
              labelProperty={labelProperty}
              sizeByProperty={sizeByProperty}
              sizeMultiplier={sizeMultiplier}
              relLineOverrides={relLineOverrides}
              onExcludeNode={handleExcludeNode}
              pkMap={pkMap}
              labelToTableLabel={labelToTableLabel}
              relationships={graphRelationships ?? []}
              showingChildrenNatural={sparql ? expandedNodes : showingChildrenNatural}
              onToggleChildren={
                sparql ? (nodeKey) => expandNode(nodeKey, true) : handleToggleChildren
              }
              onToggleChildrenBatch={
                sparql
                  ? (nodeKeys) => nodeKeys.forEach((k) => expandNode(k, true))
                  : handleToggleChildrenBatch
              }
              describable={sparql}
              keepPositions={sparql}
              onNodeDragged={sparql ? (nodeKey) => expandNode(nodeKey, false) : undefined}
              onNodeDroppedOnNode={onNodePath}
              showingChildrenCircular={showingChildrenCircular}
              onToggleChildrenCircular={handleToggleChildrenCircular}
              showingParents={showingParents}
              onToggleParents={handleToggleParents}
              onToggleParentsBatch={handleToggleParentsBatch}
              showingParentsCircular={showingParentsCircular}
              onToggleParentsCircular={handleToggleParentsCircular}
              onCyReady={(cy) => {
                canvasCyRef.current = cy;
                if (typeof window !== "undefined")
                  (window as unknown as Record<string, unknown>).__cy = cy;
              }}
              clusterLevel={clusterLevel}
              requestedView={canvasView}
              exportName={`${language}-graph`}
              note={
                <GraphCutNote
                  count={frame.truncated ? frame.nodes.size : null}
                  cut={[...overlayData.values()].find((o) => o.cut)?.cut}
                />
              }
            />
            {!inspectorVisible && (
              <Tip text={t("graphFrame.showPropertiesPanel")} named>
                <ActionIcon
                  variant="subtle"
                  className="gf-insp-show-btn"
                  onClick={() => setInspectorVisible(true)}
                  aria-label={t("graphFrame.showPropertiesPanel")}
                  data-testid="graph-frame-show-inspector-btn"
                >
                  <span aria-hidden="true">‹</span>
                </ActionIcon>
              </Tip>
            )}
            {inspectorVisible && (
              <Inspector
                selected={inspected}
                describeError={describeError}
                graphStats={selected?.kind === "node" ? selected.graphStats : undefined}
                overviewData={overviewData}
                highlight={highlight}
                onHighlight={setHighlight}
                colorOverrides={colorOverrides}
                onColorChange={onColorChange}
                onClose={() => setInspectorVisible(false)}
                width={inspectorWidth}
                onResizeStart={handleResizeStart}
                relationships={relationships}
                onSaveEdgeAlias={onSaveEdgeAlias}
                labelToTableId={labelToTableId}
              />
            )}
          </div>
        )}
        {/* An answer's panes: a query still running has none, and "No rows" is an answer. */}
        {frame.status === "done" && !frame.redirect && activeView === "table" && (
          <TableView
            columns={frame.columns}
            rows={frame.rows}
            wrap={tableWrap}
            colWidths={tableColWidths}
            setColWidths={setTableColWidths}
          />
        )}
        {frame.status === "done" &&
          activeView === "json" &&
          (() => {
            const jsonStr = JSON.stringify(frame.rows, null, 2);
            return (
              <div className={`gf-json-wrap ${HOVER_BAR_HOST}`}>
                <CodeMirror
                  className="gf-json-view"
                  value={jsonStr}
                  theme={cmTheme}
                  height="100%"
                  readOnly
                  basicSetup={{ foldGutter: true, lineNumbers: true }}
                  extensions={[jsonLang(), EditorView.lineWrapping]}
                />
                <JsonCopyButton text={jsonStr} />
              </div>
            );
          })()}
        {frame.status !== "error" && activeView === "graphstats" && hasGraph && (
          <GraphStatsPanel
            nodes={augmentedNodes}
            edges={overlayEdges.size > 0 ? new Map([...frame.edges, ...overlayEdges]) : frame.edges}
            queryStats={frame.queryStats}
          />
        )}
        {frame.status !== "error" &&
          activeView === "code" &&
          (() => {
            const jsonStr = JSON.stringify(frameCode(frame), null, 2);
            return (
              <div className={`gf-json-wrap ${HOVER_BAR_HOST}`}>
                <CodeMirror
                  className="gf-json-view"
                  value={jsonStr}
                  theme={cmTheme}
                  height="100%"
                  readOnly
                  basicSetup={{ foldGutter: true, lineNumbers: true }}
                  extensions={[jsonLang(), EditorView.lineWrapping]}
                />
                <JsonCopyButton text={jsonStr} />
              </div>
            );
          })()}
      </div>
    </div>
  );

  return (
    <>
      <div
        className={`gf-frame${expanded ? " gf-expanded" : ""}${dragOver ? " gf-frame--drag-over" : ""}`}
        style={
          expanded
            ? {
                top: `calc(2.5vh + ${modalHeaderHeight}px)`,
                height: `calc(95vh - ${modalHeaderHeight}px)`,
              }
            : undefined
        }
        {...dropTarget}
      >
        {renderHeader(false)}
        <FrameDropNotices frame={frame} />
        {!collapsed && frameBody}
        {!collapsed && !expanded && (
          <div className="gf-frame-resize-handle" onMouseDown={handleFrameResizeStart} />
        )}
      </div>
      {expanded &&
        createPortal(
          <div
            className="gf-modal-overlay"
            onClick={() => setExpanded(false)}
            onKeyDown={(e) => {
              if (e.key === "Escape") setExpanded(false);
            }}
          >
            <div
              className="gf-modal-frame"
              role="dialog"
              aria-modal="true"
              aria-label={t("graphFrame.expandedDialogLabel")}
              onClick={(e) => e.stopPropagation()}
              ref={(el) => {
                if (!el) return;
                const ro = new ResizeObserver(() => setModalHeaderHeight(el.offsetHeight));
                ro.observe(el);
                return () => ro.disconnect();
              }}
            >
              {renderHeader(true)}
            </div>
          </div>,
          document.body,
        )}
    </>
  );
}
