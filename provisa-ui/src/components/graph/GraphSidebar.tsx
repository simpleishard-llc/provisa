// Copyright (c) 2026 Kenneth Stott
// Canary: 77407c55-2cd3-4160-92e1-86e317fd31b2
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { useState, useCallback, useRef, useEffect } from "react";
import { useTranslation } from "react-i18next";
import { TextInput } from "@mantine/core";
import { labelColor, labelTextColor } from "./graph-model";
import { DatabaseIcon, HistoryIcon, StarIcon, ExportIcon, SlidersIcon } from "./GraphIcons";
import { GraphViewSettings } from "./GraphViewSettings";
import type { RelLineOverride } from "./graph-model";
import type { Relationship } from "../../types/admin";
import type { CountEntry, GraphCounts, SchemaNodeLabel, SchemaRel } from "./graph-schema-types";
import type { Favorite } from "./graph-persistence";
import {
  NodeContextMenu,
  RelContextMenu,
  type ContextMenuState,
  type RelContextMenuState,
} from "./graph-context-menus";
import { lookupRelTypes } from "./graph-lines";
import { Tip } from "../Tip";
import { chipQueries } from "./sidebarQueries";
import { SplitHandle } from "../list/SplitHandle";
import { getStored, setStored } from "../../lib/browserStorage";

/** What a class's menu is opened on, as a right click on its pill does. */
export type OpenClassMenu = (
  e: React.MouseEvent,
  target: Omit<ContextMenuState, "x" | "y">,
) => void;

/** What a relationship's menu is opened on, as a right click on its pill does. */
export type OpenRelMenu = (e: React.MouseEvent, type: string) => void;

/** What the drawing computes of every node, so a label of any kind can be sized by them. */
const GRAPH_DEGREES = ["degIn", "degOut", "degTotal", "degreeCentrality"];

interface SidebarProps {
  schemaNodeLabels: SchemaNodeLabel[];
  schemaRels: SchemaRel[];
  schemaLoading: boolean;
  /** Why /data/graph-schema gave no schema; shown where its labels and types go. */
  schemaError?: string | null;
  history: string[];
  colorOverrides: Record<string, string>;
  sizeOverrides: Record<string, number>;
  labelProperty: Record<string, string>;
  sizeByProperty: Record<string, string>;
  sizeMultiplier: Record<string, number>;
  relLineOverrides: Record<string, RelLineOverride>;
  relationships: Relationship[];
  onHistorySelect: (q: string) => void;
  onLabelClick: (label: string) => void;
  onDomainClick: (domainId: string) => void;
  onRelClick: (type: string) => void;
  onColorChange: (label: string, color: string) => void;
  onSizeChange: (label: string, size: number) => void;
  onLabelPropertyChange: (label: string, prop: string) => void;
  onSizeByPropertyChange: (label: string, prop: string) => void;
  onSizeMultiplierChange: (label: string, multiplier: number) => void;
  onRelLineChange: (type: string, override: RelLineOverride) => void;
  numericPropsByLabel: Record<string, string[]>;
  /** The tab's own language's export: Neo4j for Cypher, RDF and SPARQL results for SPARQL. */
  onExport?: () => void;
  exportLabel?: string;
  width: number;
  onWidthChange: (w: number) => void;
  highlightedLabel?: string | null;
  favorites?: Favorite[];
  onFavoriteSelect?: (query: string) => void;
  onFavoriteRun?: (query: string) => void;
  onFavoriteRename?: (id: string, name: string) => void;
  onFavoriteDelete?: (id: string) => void;
  propertyKeys?: string[];
  onPropertyKeyClick?: (key: string) => void;
  /** What /data/graph-counts said; null until it has. */
  counts?: GraphCounts | null;
  /** Why /data/graph-counts gave no counts; shown where the counts go. */
  countsError?: string | null;
  maxNodes: number;
  onMaxNodesChange: (n: number) => void;
  /** A second vocabulary's panel (SPARQL's) in place of Cypher's labels, types and keys, given what
   *  opens the menu a label pill's right click opens on Cypher's. */
  vocabulary?: (openClassMenu: OpenClassMenu, openRelMenu: OpenRelMenu) => React.ReactNode;
  /** The user's graph session (REQ-2176), listed beside the model's labels and types. */
  session?: React.ReactNode;
}

const NUMERIC_TYPES = new Set([
  "int",
  "integer",
  "bigint",
  "float",
  "double",
  "decimal",
  "numeric",
  "real",
  "number",
]);
const isNumericType = (t: string) => {
  const lower = t.toLowerCase();
  for (const nt of NUMERIC_TYPES)
    if (lower === nt || lower.startsWith(nt + "(") || lower.startsWith(nt + " ")) return true;
  return false;
};

export function Sidebar({
  schemaNodeLabels,
  schemaRels,
  schemaLoading,
  schemaError = null,
  history,
  colorOverrides,
  sizeOverrides,
  labelProperty,
  sizeByProperty,
  sizeMultiplier,
  relLineOverrides,
  relationships,
  onHistorySelect,
  onLabelClick,
  onDomainClick,
  onRelClick,
  onColorChange,
  onSizeChange,
  onLabelPropertyChange,
  onSizeByPropertyChange,
  onSizeMultiplierChange,
  onRelLineChange,
  numericPropsByLabel,
  onExport,
  exportLabel,
  width,
  onWidthChange,
  highlightedLabel,
  favorites = [],
  onFavoriteSelect,
  onFavoriteRun,
  onFavoriteRename,
  onFavoriteDelete,
  propertyKeys = [],
  onPropertyKeyClick,
  counts = null,
  countsError = null,
  maxNodes,
  onMaxNodesChange,
  vocabulary,
  session,
}: SidebarProps) {
  const { t } = useTranslation();
  const [section, setSection] = useState<"db" | "history" | "favorites" | "settings">("db");
  const [contextMenu, setContextMenu] = useState<ContextMenuState | null>(null);
  const [relContextMenu, setRelContextMenu] = useState<RelContextMenuState | null>(null);

  const readCollapsed = (key: string, def: boolean): boolean => {
    try {
      const v = getStored(key);
      return v === null ? def : v === "1";
    } catch {
      return def;
    }
  };
  const writeCollapsed = (key: string, v: boolean) => {
    try {
      setStored(key, v ? "1" : "0");
    } catch {
      /* ignore */
    }
  };

  const [nodeLabelsCollapsed, setNodeLabelsCollapsedRaw] = useState(() =>
    readCollapsed("graph-sidebar:nodeLabels:collapsed", false),
  );
  const [relTypesCollapsed, setRelTypesCollapsedRaw] = useState(() =>
    readCollapsed("graph-sidebar:relTypes:collapsed", false),
  );
  const [paramNodesCollapsed, setParamNodesCollapsedRaw] = useState(() =>
    readCollapsed("graph-sidebar:paramNodes:collapsed", false),
  );
  const [propKeysCollapsed, setPropKeysCollapsedRaw] = useState(() =>
    readCollapsed("graph-sidebar:propKeys:collapsed", false),
  );

  const setNodeLabelsCollapsed = (updater: boolean | ((prev: boolean) => boolean)) => {
    setNodeLabelsCollapsedRaw((prev) => {
      const next = typeof updater === "function" ? updater(prev) : updater;
      writeCollapsed("graph-sidebar:nodeLabels:collapsed", next);
      return next;
    });
  };
  const setParamNodesCollapsed = (updater: boolean | ((prev: boolean) => boolean)) => {
    setParamNodesCollapsedRaw((prev) => {
      const next = typeof updater === "function" ? updater(prev) : updater;
      writeCollapsed("graph-sidebar:paramNodes:collapsed", next);
      return next;
    });
  };
  const setRelTypesCollapsed = (updater: boolean | ((prev: boolean) => boolean)) => {
    setRelTypesCollapsedRaw((prev) => {
      const next = typeof updater === "function" ? updater(prev) : updater;
      writeCollapsed("graph-sidebar:relTypes:collapsed", next);
      return next;
    });
  };
  const setPropKeysCollapsed = (updater: boolean | ((prev: boolean) => boolean)) => {
    setPropKeysCollapsedRaw((prev) => {
      const next = typeof updater === "function" ? updater(prev) : updater;
      writeCollapsed("graph-sidebar:propKeys:collapsed", next);
      return next;
    });
  };
  const [pickedNodeLabelsPage, setNodeLabelsPage] = useState(0);
  const [pickedRelTypesPage, setRelTypesPage] = useState(0);
  const SCHEMA_PAGE_SIZE = 50;
  // The page shown is the one picked, within the list as it now is: a list that shrinks (a domain
  // deselected) past the page picked shows its last page, not an empty one with no pager.
  // A count the engine could not make is "?", never 0; the "*" pill's hint names each one and why.
  const total = (n: number | null) => (n === null ? "?" : n.toLocaleString());
  const uncounted = (entries: Record<string, CountEntry> | undefined) => {
    const missing = Object.entries(entries ?? {}).filter(([, e]) => e.count === null);
    return missing.length === 0
      ? null
      : t("graphSidebar.notCounted", {
          list: missing.map(([name, e]) => `${name} (${e.error})`).join("; "),
        });
  };
  const lastPage = (count: number) => Math.max(0, Math.ceil(count / SCHEMA_PAGE_SIZE) - 1);
  const nodeLabelsPage = Math.min(pickedNodeLabelsPage, lastPage(schemaNodeLabels.length));
  const relTypesPage = Math.min(
    pickedRelTypesPage,
    lastPage(new Set(schemaRels.map((r) => r.type)).size),
  );
  const dragging = useRef(false);
  const [renamingId, setRenamingId] = useState<string | null>(null);
  const [renameValue, setRenameValue] = useState("");
  const renameInputRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    if (renamingId && renameInputRef.current) renameInputRef.current.select();
  }, [renamingId]);

  const commitRename = useCallback(() => {
    if (renamingId && renameValue.trim()) onFavoriteRename?.(renamingId, renameValue.trim());
    setRenamingId(null);
  }, [renamingId, renameValue, onFavoriteRename]);

  // The handle starts the drag on pointerdown, whose preventDefault suppresses the compatibility
  // mouse events: the drag follows pointer events (REQ-2277).
  const onResizeStart = useCallback(
    (e: React.PointerEvent) => {
      e.preventDefault();
      dragging.current = true;
      const startX = e.clientX;
      const startW = width;
      const onMove = (ev: PointerEvent) => {
        if (!dragging.current) return;
        const next = Math.max(160, Math.min(480, startW + ev.clientX - startX));
        onWidthChange(next);
      };
      const onUp = () => {
        dragging.current = false;
        window.removeEventListener("pointermove", onMove);
        window.removeEventListener("pointerup", onUp);
      };
      window.addEventListener("pointermove", onMove);
      window.addEventListener("pointerup", onUp);
    },
    [width, onWidthChange],
  );

  const onHandleKeyDown = (e: React.KeyboardEvent) => {
    if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
    e.preventDefault();
    onWidthChange(Math.max(160, Math.min(480, width + (e.key === "ArrowRight" ? 32 : -32))));
  };

  const handleNodeRightClick = useCallback(
    (e: React.MouseEvent, node: SchemaNodeLabel) => {
      e.preventDefault();
      const compoundLabel = node.domainLabel
        ? `${node.domainLabel}:${node.tableLabel}`
        : node.tableLabel;
      const numericFromSchema = node.nativeFilterColumns
        .filter((c) => isNumericType(c.type))
        .map((c) => c.name);
      const numericFromPropertyTypes = Object.entries(node.propertyTypes)
        .filter(([, t]) => isNumericType(t))
        .map(([k]) => k);
      const numericFromData = numericPropsByLabel[node.tableLabel] ?? [];
      const numericProperties = [
        ...new Set([
          ...numericFromSchema,
          ...numericFromPropertyTypes,
          ...numericFromData,
          ...GRAPH_DEGREES,
        ]),
      ];
      setContextMenu({
        x: e.clientX,
        y: e.clientY,
        compoundLabel,
        tableLabel: node.tableLabel,
        properties: node.properties,
        numericProperties,
      });
    },
    [numericPropsByLabel],
  );

  const openClassMenu = useCallback<OpenClassMenu>((e, target) => {
    e.preventDefault();
    setContextMenu({
      ...target,
      x: e.clientX,
      y: e.clientY,
      numericProperties: [...target.numericProperties, ...GRAPH_DEGREES],
    });
  }, []);

  const handleRelRightClick = useCallback((e: React.MouseEvent, type: string) => {
    e.preventDefault();
    setRelContextMenu({ x: e.clientX, y: e.clientY, type });
  }, []);

  const pagedNodeLabels = [...schemaNodeLabels]
    .map((n) => ({
      node: n,
      compoundLabel: n.domainLabel ? `${n.domainLabel}:${n.tableLabel}` : n.tableLabel,
    }))
    .sort((a, b) => a.node.tableLabel.localeCompare(b.node.tableLabel))
    .slice(nodeLabelsPage * SCHEMA_PAGE_SIZE, (nodeLabelsPage + 1) * SCHEMA_PAGE_SIZE);
  const paramNodeLabels = pagedNodeLabels.filter(({ node }) => node.nativeFilterColumns.length > 0);
  // REQ-2376: what the chips run, each label and relationship type the sidebar lists named.
  const queries = chipQueries(schemaNodeLabels, schemaRels, onPropertyKeyClick ? propertyKeys : []);
  const { allNodes, allRels, types: typeQueries, keys: keyQueries } = queries;

  const renderNodeChip = ({
    node,
    compoundLabel,
  }: {
    node: SchemaNodeLabel;
    compoundLabel: string;
  }) => {
    const chipHint =
      node.nativeFilterColumns.length > 0
        ? t("graphSidebar.needsParams", {
            params: node.nativeFilterColumns.map((c) => c.name).join(", "),
          })
        : `MATCH (n:${compoundLabel}) RETURN n LIMIT 25`;
    const color = colorOverrides[compoundLabel] ?? labelColor(compoundLabel);
    return (
      <div key={compoundLabel} className="graph-label-item">
        <Tip text={chipHint}>
          <button
            type="button"
            className={`graph-label-pill${highlightedLabel === compoundLabel ? " graph-label-pill--highlight" : ""}`}
            style={{ background: color, color: labelTextColor(color) }}
            draggable
            data-testid={`graph-label-${compoundLabel}`}
            onDragStart={(e) => e.dataTransfer.setData("text/x-provisa-label", compoundLabel)}
            onClick={() => onLabelClick(compoundLabel)}
            onContextMenu={(e) => handleNodeRightClick(e, node)}
          >
            {node.tableLabel}
            {counts?.label_counts[compoundLabel] !== undefined && (
              <span
                style={{
                  opacity: 0.7,
                  fontSize: "0.7em",
                  marginInlineStart: "0.25em",
                }}
              >
                ({total(counts.label_counts[compoundLabel].count)})
              </span>
            )}
          </button>
        </Tip>
      </div>
    );
  };

  return (
    <aside className="graph-sidebar" style={{ width }}>
      <div className="graph-sidebar-tabs" role="tablist">
        <Tip text={t("graphSidebar.tabDatabase")}>
          <Tip text={t("graphSidebar.tabDatabase")} named>
            <button
              type="button"
              className={`graph-sidebar-tab ${section === "db" ? "active" : ""}`}
              onClick={() => setSection("db")}
              aria-label={t("graphSidebar.tabDatabase")}
              aria-selected={section === "db"}
              role="tab"
              data-testid="graph-sidebar-tab-db"
            >
              <DatabaseIcon size={15} />
            </button>
          </Tip>
        </Tip>
        <Tip text={t("graphSidebar.tabHistory")}>
          <Tip text={t("graphSidebar.tabHistory")} named>
            <button
              type="button"
              className={`graph-sidebar-tab ${section === "history" ? "active" : ""}`}
              onClick={() => setSection("history")}
              aria-label={t("graphSidebar.tabHistory")}
              aria-selected={section === "history"}
              role="tab"
              data-testid="graph-sidebar-tab-history"
            >
              <HistoryIcon size={15} />
            </button>
          </Tip>
        </Tip>
        <Tip text={t("graphSidebar.tabFavorites")}>
          <Tip text={t("graphSidebar.tabFavorites")} named>
            <button
              type="button"
              className={`graph-sidebar-tab ${section === "favorites" ? "active" : ""}`}
              onClick={() => setSection("favorites")}
              aria-label={t("graphSidebar.tabFavorites")}
              aria-selected={section === "favorites"}
              role="tab"
              data-testid="graph-sidebar-tab-favorites"
            >
              <StarIcon size={15} />
            </button>
          </Tip>
        </Tip>
        <Tip text={t("graphSidebar.tabSettings")}>
          <Tip text={t("graphSidebar.tabSettings")} named>
            <button
              type="button"
              className={`graph-sidebar-tab ${section === "settings" ? "active" : ""}`}
              onClick={() => setSection("settings")}
              aria-label={t("graphSidebar.tabSettings")}
              aria-selected={section === "settings"}
              role="tab"
              data-testid="graph-sidebar-tab-settings"
            >
              <SlidersIcon size={15} />
            </button>
          </Tip>
        </Tip>
        {onExport && exportLabel && (
          <Tip text={exportLabel}>
            <Tip text={exportLabel} named>
              <button
                type="button"
                className="graph-sidebar-tab"
                onClick={onExport}
                aria-label={exportLabel}
                data-testid="graph-sidebar-tab-export"
              >
                <ExportIcon size={15} />
              </button>
            </Tip>
          </Tip>
        )}
      </div>

      <div className="graph-sidebar-body">
        {/* REQ-2135: SPARQL's vocabulary, where Cypher's labels and types are. */}
        {section === "db" && vocabulary?.(openClassMenu, handleRelRightClick)}
        {section === "db" && !vocabulary && (
          <>
            {!schemaLoading &&
              (() => {
                const domainLabels = [
                  ...new Set(
                    schemaNodeLabels.map((n) => n.domainLabel).filter(Boolean) as string[],
                  ),
                ].sort();
                return domainLabels.length > 0 ? (
                  <div className="graph-schema-section">
                    <div className="graph-schema-heading">{t("graphSidebar.domainLabels")}</div>
                    <div className="graph-label-list">
                      {domainLabels.map((lbl) => {
                        const color = colorOverrides[lbl] ?? labelColor(lbl);
                        return (
                          <div key={lbl} className="graph-label-item">
                            <Tip text={`MATCH (n:${lbl}) RETURN n LIMIT 25`}>
                              <button
                                type="button"
                                className={`graph-label-pill${highlightedLabel === lbl ? " graph-label-pill--highlight" : ""}`}
                                style={{ background: color, color: labelTextColor(color) }}
                                draggable
                                onDragStart={(e) =>
                                  e.dataTransfer.setData("text/x-provisa-domain", lbl)
                                }
                                onClick={() => onDomainClick(lbl)}
                                onContextMenu={(e) => {
                                  e.preventDefault();
                                  const domainNumeric = [
                                    ...new Set([
                                      ...schemaNodeLabels
                                        .filter((n) => n.domainLabel === lbl)
                                        .flatMap((n) => numericPropsByLabel[n.tableLabel] ?? []),
                                      ...GRAPH_DEGREES,
                                    ]),
                                  ];
                                  setContextMenu({
                                    x: e.clientX,
                                    y: e.clientY,
                                    compoundLabel: lbl,
                                    tableLabel: lbl,
                                    properties: [],
                                    numericProperties: domainNumeric,
                                  });
                                }}
                              >
                                {lbl}
                              </button>
                            </Tip>
                          </div>
                        );
                      })}
                    </div>
                  </div>
                ) : null;
              })()}
            <div className="graph-schema-section">
              <button
                type="button"
                className="graph-schema-heading graph-schema-heading--collapsible"
                onClick={() => setNodeLabelsCollapsed((c) => !c)}
                aria-expanded={!nodeLabelsCollapsed}
                data-testid="graph-sidebar-node-labels-toggle"
              >
                {t("graphSidebar.nodes")}
                <span
                  className={`graph-schema-chevron ${nodeLabelsCollapsed ? "graph-schema-chevron--collapsed" : ""}`}
                  aria-hidden="true"
                >
                  ▾
                </span>
              </button>
              {!nodeLabelsCollapsed &&
                (schemaLoading ? (
                  <div className="graph-schema-empty">{t("graphSidebar.loading")}</div>
                ) : schemaError !== null ? (
                  <div className="graph-schema-empty" role="alert" data-testid="graph-schema-error">
                    {t("graphSidebar.schemaFailed", { error: schemaError })}
                  </div>
                ) : schemaNodeLabels.length === 0 ? (
                  <div className="graph-schema-empty">{t("graphSidebar.noLabelsFound")}</div>
                ) : (
                  <div className="graph-label-list">
                    {countsError !== null && (
                      <div
                        className="graph-schema-empty"
                        role="alert"
                        data-testid="graph-counts-error"
                      >
                        {t("graphSidebar.countsFailed", { error: countsError })}
                      </div>
                    )}
                    <div className="graph-label-item">
                      <Tip text={uncounted(counts?.label_counts) ?? allNodes ?? undefined}>
                        <button
                          type="button"
                          className="graph-label-pill graph-label-pill--all"
                          onClick={() => onLabelClick("*")}
                          disabled={allNodes === null}
                          data-testid="graph-all-nodes"
                        >
                          *(
                          {countsError !== null
                            ? "?"
                            : counts === null
                              ? schemaNodeLabels.length
                              : total(counts.node_count)}
                          )
                        </button>
                      </Tip>
                    </div>
                    {pagedNodeLabels
                      .filter(({ node }) => node.nativeFilterColumns.length === 0)
                      .map(renderNodeChip)}
                    {(() => {
                      const sorted = [...schemaNodeLabels].sort((a, b) =>
                        a.tableLabel.localeCompare(b.tableLabel),
                      );
                      const totalPages = Math.max(1, Math.ceil(sorted.length / SCHEMA_PAGE_SIZE));
                      if (totalPages === 1) return null;
                      return (
                        <div
                          style={{
                            display: "flex",
                            gap: "0.25rem",
                            padding: "0.4rem 0",
                            fontSize: "0.65rem",
                            color: "var(--text-muted)",
                            justifyContent: "center",
                          }}
                        >
                          <button
                            type="button"
                            onClick={() => setNodeLabelsPage(0)}
                            disabled={nodeLabelsPage === 0}
                            aria-label={t("graphSidebar.firstPage")}
                            style={{
                              background: "none",
                              border: "none",
                              cursor: nodeLabelsPage > 0 ? "pointer" : "default",
                              padding: "0.1rem 0.2rem",
                              color: "var(--text-muted)",
                              opacity: nodeLabelsPage > 0 ? 1 : 0.4,
                            }}
                          >
                            «
                          </button>
                          <button
                            type="button"
                            onClick={() => setNodeLabelsPage(nodeLabelsPage - 1)}
                            disabled={nodeLabelsPage === 0}
                            aria-label={t("graphSidebar.previousPage")}
                            style={{
                              background: "none",
                              border: "none",
                              cursor: nodeLabelsPage > 0 ? "pointer" : "default",
                              padding: "0.1rem 0.2rem",
                              color: "var(--text-muted)",
                              opacity: nodeLabelsPage > 0 ? 1 : 0.4,
                            }}
                          >
                            ‹
                          </button>
                          <span>
                            {t("graphSidebar.pageIndicator", {
                              page: nodeLabelsPage + 1,
                              total: totalPages,
                            })}
                          </span>
                          <button
                            type="button"
                            onClick={() => setNodeLabelsPage(nodeLabelsPage + 1)}
                            disabled={nodeLabelsPage >= totalPages - 1}
                            aria-label={t("graphSidebar.nextPage")}
                            style={{
                              background: "none",
                              border: "none",
                              cursor: nodeLabelsPage < totalPages - 1 ? "pointer" : "default",
                              padding: "0.1rem 0.2rem",
                              color: "var(--text-muted)",
                              opacity: nodeLabelsPage < totalPages - 1 ? 1 : 0.4,
                            }}
                          >
                            ›
                          </button>
                          <button
                            type="button"
                            onClick={() => setNodeLabelsPage(totalPages - 1)}
                            disabled={nodeLabelsPage >= totalPages - 1}
                            aria-label={t("graphSidebar.lastPage")}
                            style={{
                              background: "none",
                              border: "none",
                              cursor: nodeLabelsPage < totalPages - 1 ? "pointer" : "default",
                              padding: "0.1rem 0.2rem",
                              color: "var(--text-muted)",
                              opacity: nodeLabelsPage < totalPages - 1 ? 1 : 0.4,
                            }}
                          >
                            »
                          </button>
                        </div>
                      );
                    })()}
                  </div>
                ))}
            </div>

            {paramNodeLabels.length > 0 && !schemaLoading && schemaError === null && (
              <div className="graph-schema-section">
                <button
                  type="button"
                  className="graph-schema-heading graph-schema-heading--collapsible"
                  onClick={() => setParamNodesCollapsed((c) => !c)}
                  aria-expanded={!paramNodesCollapsed}
                  data-testid="graph-sidebar-param-nodes-toggle"
                >
                  {t("graphSidebar.parameterizedNodes")}
                  <span
                    className={`graph-schema-chevron ${paramNodesCollapsed ? "graph-schema-chevron--collapsed" : ""}`}
                    aria-hidden="true"
                  >
                    ▾
                  </span>
                </button>
                {!paramNodesCollapsed && (
                  <div className="graph-label-list">{paramNodeLabels.map(renderNodeChip)}</div>
                )}
              </div>
            )}

            <div className="graph-schema-section">
              <button
                type="button"
                className="graph-schema-heading graph-schema-heading--collapsible"
                onClick={() => setRelTypesCollapsed((c) => !c)}
                aria-expanded={!relTypesCollapsed}
                data-testid="graph-sidebar-rel-types-toggle"
              >
                {t("graphSidebar.relationshipTypes")}
                <span
                  className={`graph-schema-chevron ${relTypesCollapsed ? "graph-schema-chevron--collapsed" : ""}`}
                  aria-hidden="true"
                >
                  ▾
                </span>
              </button>
              {!relTypesCollapsed &&
                (schemaLoading ? (
                  <div className="graph-schema-empty">{t("graphSidebar.loading")}</div>
                ) : schemaError !== null ? (
                  <div className="graph-schema-empty" role="alert">
                    {t("graphSidebar.schemaFailed", { error: schemaError })}
                  </div>
                ) : schemaRels.length === 0 ? (
                  <div className="graph-schema-empty">{t("graphSidebar.noRelTypesFound")}</div>
                ) : (
                  <div className="graph-label-list">
                    {(() => {
                      const uniqueRels = [...new Map(schemaRels.map((r) => [r.type, r])).values()];
                      const paged = uniqueRels.slice(
                        relTypesPage * SCHEMA_PAGE_SIZE,
                        (relTypesPage + 1) * SCHEMA_PAGE_SIZE,
                      );
                      return [
                        <div key="__all__" className="graph-label-item">
                          <Tip text={uncounted(counts?.rel_counts) ?? allRels ?? undefined}>
                            <button
                              type="button"
                              className="graph-label-pill graph-label-pill--all"
                              onClick={() => onRelClick("*")}
                              disabled={allRels === null}
                              data-testid="graph-all-rels"
                            >
                              *(
                              {countsError !== null
                                ? "?"
                                : counts === null
                                  ? uniqueRels.length
                                  : total(counts.rel_count)}
                              )
                            </button>
                          </Tip>
                        </div>,
                        ...paged.map(({ type }) => (
                          <div key={type} className="graph-label-item">
                            <Tip text={typeQueries.get(type) ?? undefined}>
                              <button
                                type="button"
                                className="graph-rel-badge"
                                disabled={!typeQueries.get(type)}
                                onClick={() => onRelClick(type)}
                                onContextMenu={(e) => handleRelRightClick(e, type)}
                              >
                                {type}
                              </button>
                            </Tip>
                          </div>
                        )),
                      ];
                    })()}
                    {(() => {
                      const uniqueRels = [...new Map(schemaRels.map((r) => [r.type, r])).values()];
                      const totalPages = Math.max(
                        1,
                        Math.ceil(uniqueRels.length / SCHEMA_PAGE_SIZE),
                      );
                      if (totalPages === 1) return null;
                      return (
                        <div
                          style={{
                            display: "flex",
                            gap: "0.25rem",
                            padding: "0.4rem 0",
                            fontSize: "0.65rem",
                            color: "var(--text-muted)",
                            justifyContent: "center",
                          }}
                        >
                          <button
                            type="button"
                            onClick={() => setRelTypesPage(0)}
                            disabled={relTypesPage === 0}
                            aria-label={t("graphSidebar.firstPage")}
                            style={{
                              background: "none",
                              border: "none",
                              cursor: relTypesPage > 0 ? "pointer" : "default",
                              padding: "0.1rem 0.2rem",
                              color: "var(--text-muted)",
                              opacity: relTypesPage > 0 ? 1 : 0.4,
                            }}
                          >
                            «
                          </button>
                          <button
                            type="button"
                            onClick={() => setRelTypesPage(relTypesPage - 1)}
                            disabled={relTypesPage === 0}
                            aria-label={t("graphSidebar.previousPage")}
                            style={{
                              background: "none",
                              border: "none",
                              cursor: relTypesPage > 0 ? "pointer" : "default",
                              padding: "0.1rem 0.2rem",
                              color: "var(--text-muted)",
                              opacity: relTypesPage > 0 ? 1 : 0.4,
                            }}
                          >
                            ‹
                          </button>
                          <span>
                            {t("graphSidebar.pageIndicator", {
                              page: relTypesPage + 1,
                              total: totalPages,
                            })}
                          </span>
                          <button
                            type="button"
                            onClick={() => setRelTypesPage(relTypesPage + 1)}
                            disabled={relTypesPage >= totalPages - 1}
                            aria-label={t("graphSidebar.nextPage")}
                            style={{
                              background: "none",
                              border: "none",
                              cursor: relTypesPage < totalPages - 1 ? "pointer" : "default",
                              padding: "0.1rem 0.2rem",
                              color: "var(--text-muted)",
                              opacity: relTypesPage < totalPages - 1 ? 1 : 0.4,
                            }}
                          >
                            ›
                          </button>
                          <button
                            type="button"
                            onClick={() => setRelTypesPage(totalPages - 1)}
                            disabled={relTypesPage >= totalPages - 1}
                            aria-label={t("graphSidebar.lastPage")}
                            style={{
                              background: "none",
                              border: "none",
                              cursor: relTypesPage < totalPages - 1 ? "pointer" : "default",
                              padding: "0.1rem 0.2rem",
                              color: "var(--text-muted)",
                              opacity: relTypesPage < totalPages - 1 ? 1 : 0.4,
                            }}
                          >
                            »
                          </button>
                        </div>
                      );
                    })()}
                  </div>
                ))}
            </div>

            {session}
            {propertyKeys.length > 0 && (
              <div className="graph-schema-section">
                <button
                  type="button"
                  className="graph-schema-heading graph-schema-heading--collapsible"
                  onClick={() => setPropKeysCollapsed((c) => !c)}
                  aria-expanded={!propKeysCollapsed}
                  data-testid="graph-sidebar-prop-keys-toggle"
                >
                  {t("graphSidebar.propertyKeys")}
                  <span
                    className={`graph-schema-chevron ${propKeysCollapsed ? "graph-schema-chevron--collapsed" : ""}`}
                    aria-hidden="true"
                  >
                    ▾
                  </span>
                </button>
                {!propKeysCollapsed && (
                  <div className="graph-prop-key-list">
                    {[...propertyKeys].sort().map((k) => (
                      <Tip key={k} text={keyQueries.get(k) ?? undefined}>
                        <button
                          type="button"
                          className={`graph-prop-key-tag${keyQueries.get(k) ? " graph-prop-key-tag--clickable" : ""}`}
                          disabled={!keyQueries.get(k)}
                          onClick={() => onPropertyKeyClick?.(k)}
                        >
                          {k}
                        </button>
                      </Tip>
                    ))}
                  </div>
                )}
              </div>
            )}
          </>
        )}

        {section === "history" && (
          <div className="graph-schema-section">
            <div className="graph-schema-heading">{t("graphSidebar.history")}</div>
            {history.length === 0 ? (
              <div className="graph-schema-empty">{t("graphSidebar.noHistory")}</div>
            ) : (
              <div className="graph-history-list">
                {history.map((q, i) => (
                  <Tip key={i} text={q}>
                    <button
                      type="button"
                      className="graph-history-item"
                      onClick={() => onHistorySelect(q)}
                    >
                      {q}
                    </button>
                  </Tip>
                ))}
              </div>
            )}
          </div>
        )}

        {section === "settings" && (
          <GraphViewSettings maxNodes={maxNodes} onMaxNodesChange={onMaxNodesChange} />
        )}

        {section === "favorites" && (
          <div className="graph-schema-section">
            <div className="graph-schema-heading">{t("graphSidebar.favorites")}</div>
            {favorites.length === 0 ? (
              <div className="graph-schema-empty">{t("graphSidebar.noFavorites")}</div>
            ) : (
              <div className="graph-history-list">
                {[...favorites]
                  .sort((a, b) => b.ts - a.ts)
                  .map((fav) => (
                    <div key={fav.id} className="graph-fav-item">
                      {renamingId === fav.id ? (
                        <TextInput
                          ref={renameInputRef}
                          aria-label={t("graphSidebar.renameFavoriteInput")}
                          classNames={{ input: "graph-fav-rename-input" }}
                          value={renameValue}
                          onChange={(e) => setRenameValue(e.target.value)}
                          onKeyDown={(e) => {
                            if (e.key === "Enter") commitRename();
                            if (e.key === "Escape") setRenamingId(null);
                          }}
                          onBlur={commitRename}
                        />
                      ) : (
                        <>
                          <Tip text={t("graphSidebar.run")} named>
                            <button
                              type="button"
                              className="graph-fav-run"
                              aria-label={t("graphSidebar.run")}
                              onClick={(e) => {
                                e.stopPropagation();
                                onFavoriteRun?.(fav.query);
                              }}
                            >
                              ▶
                            </button>
                          </Tip>
                          <Tip text={fav.query}>
                            <button
                              type="button"
                              className="graph-fav-label"
                              onClick={() => onFavoriteSelect?.(fav.query)}
                            >
                              {fav.label}
                            </button>
                          </Tip>
                          <Tip text={t("graphSidebar.rename")} named>
                            <button
                              type="button"
                              className="graph-fav-rename-btn"
                              aria-label={t("graphSidebar.rename")}
                              onClick={(e) => {
                                e.stopPropagation();
                                setRenameValue(fav.label);
                                setRenamingId(fav.id);
                              }}
                            >
                              ✎
                            </button>
                          </Tip>
                          <Tip text={t("graphSidebar.remove")} named>
                            <button
                              type="button"
                              className="graph-fav-del"
                              aria-label={t("graphSidebar.remove")}
                              onClick={() => onFavoriteDelete?.(fav.id)}
                            >
                              ✕
                            </button>
                          </Tip>
                        </>
                      )}
                    </div>
                  ))}
              </div>
            )}
          </div>
        )}
      </div>

      {/* REQ-2277: the splitter every Explore surface uses; it stands at the sidebar's right edge. */}
      <div className="graph-sidebar-resizer">
        <SplitHandle
          orientation="vertical"
          label={t("graphSidebar.resizeSidebar")}
          onPointerDown={onResizeStart}
          onKeyDown={onHandleKeyDown}
          testId="graph-sidebar-handle"
        />
      </div>

      {contextMenu && (
        <NodeContextMenu
          menu={contextMenu}
          colorOverrides={colorOverrides}
          sizeOverrides={sizeOverrides}
          labelProperty={labelProperty}
          sizeByProperty={sizeByProperty}
          sizeMultiplier={sizeMultiplier}
          onColorChange={onColorChange}
          onSizeChange={onSizeChange}
          onLabelPropertyChange={onLabelPropertyChange}
          onSizeByPropertyChange={onSizeByPropertyChange}
          onSizeMultiplierChange={onSizeMultiplierChange}
          onClose={() => setContextMenu(null)}
        />
      )}
      {relContextMenu && (
        <RelContextMenu
          menu={relContextMenu}
          relLineOverrides={relLineOverrides}
          lookups={lookupRelTypes(relationships)}
          onRelLineChange={onRelLineChange}
          onClose={() => setRelContextMenu(null)}
        />
      )}
    </aside>
  );
}
