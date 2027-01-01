// Copyright (c) 2026 Kenneth Stott
// Canary: e5692b82-a5ec-4d86-9cd1-51afff8d3874
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

/* eslint-disable react-hooks/refs --
   A prev-value ref gates the documented render-phase setState that resyncs the
   alias inputs when the selected edge changes; this is intentional. */

import { useRef, useState, useMemo } from "react";
import { useTranslation } from "react-i18next";
import {
  ActionIcon,
  Badge,
  Button,
  Group,
  Menu,
  Table,
  Text,
  TextInput,
  useComputedColorScheme,
} from "@mantine/core";
import { Braces, Check, ChevronRight, ExternalLink, X } from "lucide-react";
import { Link } from "react-router-dom";
import { entityHref } from "../../lib/entityHref";
import type { Relationship } from "../../types/admin";
import { INJECTED_PROPS, PALETTE, labelColor, labelTextColor, ownColumnName } from "./graph-model";
import type { GNode, GEdge, GraphStats } from "./graph-model";
import type { CanvasHighlight } from "./canvas/canvas-types";
import CodeMirror from "@uiw/react-codemirror";
import { json as jsonLang } from "@codemirror/lang-json";
import { oneDark } from "@codemirror/theme-one-dark";
import { CopySymbolButton } from "../CopyButton";
import { Tip } from "../Tip";
import { PropBadge, RelShapeBadge } from "../relationships/RelShape";

interface OverviewData {
  nodesByLabel: [string, number][];
  edgesByType: [string, number][];
  nodeCount: number;
  edgeCount: number;
}

interface InspectorProps {
  /** Why a SPARQL node's properties could not be read, said where they would be listed. */
  describeError?: string;
  selected: { kind: "node"; data: GNode } | { kind: "edge"; data: GEdge } | null;
  graphStats?: GraphStats;
  overviewData?: OverviewData;
  /** The Overview pill picked out in the frame's graph, and how a pill picks one (or clears it). */
  highlight?: CanvasHighlight | null;
  onHighlight?: (highlight: CanvasHighlight | null) => void;
  colorOverrides: Record<string, string>;
  onColorChange: (label: string, color: string) => void;
  onClose: () => void;
  width: number;
  onResizeStart: (e: React.MouseEvent) => void;
  relationships?: Relationship[];
  /** Save the edge's aliases; the server's refusal of them, or null when saved. */
  onSaveEdgeAlias?: (relId: number, cqlAlias: string, gqlAlias: string) => Promise<string | null>;
  /** Each node label's registered table, which a node links to. */
  labelToTableId: Record<string, number>;
}

export function Inspector({
  selected,
  describeError,
  graphStats,
  overviewData,
  highlight = null,
  onHighlight,
  colorOverrides,
  onColorChange,
  onClose,
  width,
  onResizeStart,
  relationships,
  onSaveEdgeAlias,
  labelToTableId,
}: InspectorProps) {
  const { t } = useTranslation();
  const cmTheme = useComputedColorScheme("light") === "dark" ? oneDark : undefined;
  const [inspView, setInspView] = useState<"details" | "json">("details");
  const [showPalette, setShowPalette] = useState(false);
  const [edgeCql, setEdgeCql] = useState("");
  const [edgeGql, setEdgeGql] = useState("");
  const [savingAlias, setSavingAlias] = useState(false);
  // Why the aliases were not saved: the server's refusal, or the error it raised.
  const [aliasError, setAliasError] = useState("");

  const matchedRel = useMemo(() => {
    if (!selected || selected.kind !== "edge" || !relationships) return null;
    // REQ-2168: a virtual edge is no declared relationship's, whatever type it was given.
    if (selected.data.virtual) return null;
    const edgeType = (selected.data as GEdge).type;
    // REQ-1586: a junction-backed row is exposed under its nomination, not its alias, so matching
    // on the alias would leave every junction edge without its relationship row here.
    return relationships.find((r) => r.cypherType === edgeType) ?? null;
  }, [selected, relationships]);

  const prevRelId = useRef<number | null>(null);
  if (matchedRel && matchedRel.id !== prevRelId.current) {
    prevRelId.current = matchedRel.id;
    setEdgeCql(matchedRel.alias ?? "");
    setEdgeGql(matchedRel.graphqlAlias ?? "");
  }
  if (!matchedRel && prevRelId.current !== null) {
    prevRelId.current = null;
    setEdgeCql("");
    setEdgeGql("");
  }

  // An Overview pill picks out its label's nodes (or its type's edges) in the frame's graph; the
  // same pill again clears it (GraphCanvas.highlight).
  const isLit = (kind: CanvasHighlight["kind"], value: string) =>
    highlight !== null && highlight.kind === kind && highlight.value === value;
  const pill = (kind: CanvasHighlight["kind"], value: string) => ({
    component: "button" as const,
    type: "button" as const,
    "aria-pressed": isLit(kind, value),
    "data-testid": `overview-pill-${kind}-${value}`,
    onClick: () => onHighlight?.(isLit(kind, value) ? null : { kind, value }),
  });
  const isN = selected !== null && selected.kind === "node";
  const label = selected ? (isN ? selected.data.label : (selected.data as GEdge).type) : "";
  const color = colorOverrides[label] ?? labelColor(label);

  const nodeLabel = selected && isN ? (selected.data as GNode).label : "";
  const colonIdx = nodeLabel.indexOf(":");
  const typeName = colonIdx > 0 ? nodeLabel.slice(colonIdx + 1) : nodeLabel;
  const domainPrefix = colonIdx > 0 ? nodeLabel.slice(0, colonIdx) : null;

  const propRows: [string, unknown][] = useMemo(() => {
    if (!selected) return [];
    const props = selected.data.properties ?? {};
    if (isN) {
      // A node shows its own properties only: its key as the server gives it (`_id`) first, then
      // its columns by name -- never the drawing's internal id, never a value made up for a column
      // the row did not carry.
      const keyRow: [string, unknown][] = "_id" in props ? [["_id", props._id]] : [];
      // A SPARQL node's own column named as its caption is, saying the same: one row, the column's.
      const node = selected.data as GNode;
      const restated = (k: string) =>
        Object.keys(node.propertyIris ?? {}).some(
          (column) => ownColumnName(node, column) === k && props[column] === props[k],
        );
      return [
        ...keyRow,
        ...Object.entries(props)
          .filter(([k]) => k !== "_id" && !INJECTED_PROPS.has(k) && !restated(k))
          .sort(([a], [b]) => a.localeCompare(b)),
      ];
    }
    const e = selected.data as GEdge;
    return [
      ["<id>", e.identity],
      ["start", e.start],
      ["end", e.end],
      ...Object.entries(props).sort(([a], [b]) => a.localeCompare(b)),
    ] as [string, unknown][];
  }, [selected, isN]);

  if (!selected) {
    return (
      <div className="gf-inspector" style={{ width, flexShrink: 0 }}>
        <div
          className="gf-inspector-resize-handle"
          role="separator"
          aria-orientation="vertical"
          aria-label={t("graphInspector.resizePanel")}
          onMouseDown={onResizeStart}
        />
        <div className="gf-insp-header">
          <Text component="span" className="gf-insp-header-title">
            {t("graphInspector.overview")}
          </Text>
          <div className="gf-insp-header-actions">
            <ActionIcon
              variant="subtle"
              size="sm"
              className="gf-insp-close"
              aria-label={t("graphInspector.hidePanel")}
              onClick={onClose}
              data-testid="inspector-hide"
            >
              <ChevronRight size={14} />
            </ActionIcon>
          </div>
        </div>
        {overviewData && overviewData.nodeCount > 0 ? (
          <div className="gf-overview">
            <div className="gf-overview-section-label">{t("graphInspector.nodeLabels")}</div>
            <div className="gf-overview-chips">
              <Badge
                variant="filled"
                radius="xl"
                className="gf-overview-chip gf-overview-chip--all"
              >
                *({overviewData.nodeCount.toLocaleString()})
              </Badge>
              {overviewData.nodesByLabel.map(([lbl, cnt]) => (
                <Badge
                  key={lbl}
                  variant="filled"
                  radius="xl"
                  className={`gf-overview-chip${isLit("label", lbl) ? " gf-overview-chip--on" : ""}`}
                  style={{
                    background: colorOverrides[lbl] ?? labelColor(lbl),
                    color: labelTextColor(colorOverrides[lbl] ?? labelColor(lbl)),
                  }}
                  {...pill("label", lbl)}
                >
                  {lbl} ({cnt.toLocaleString()})
                </Badge>
              ))}
            </div>
            <div className="gf-overview-section-label">{t("graphInspector.relationshipTypes")}</div>
            <div className="gf-overview-chips">
              <Badge
                variant="filled"
                radius="xl"
                className="gf-overview-chip gf-overview-chip--all"
              >
                *({overviewData.edgeCount.toLocaleString()})
              </Badge>
              {overviewData.edgesByType.map(([type, cnt]) => (
                <Badge
                  key={type}
                  variant="filled"
                  radius="sm"
                  className={`gf-overview-chip gf-overview-chip--rel${isLit("type", type) ? " gf-overview-chip--on" : ""}`}
                  {...pill("type", type)}
                >
                  {type} ({cnt.toLocaleString()})
                </Badge>
              ))}
            </div>
            <div className="gf-overview-summary">
              {t("graphInspector.summary", {
                nodeCount: overviewData.nodeCount.toLocaleString(),
                edgeCount: overviewData.edgeCount.toLocaleString(),
              })}
            </div>
          </div>
        ) : (
          <div className="gf-inspector-hint">{t("graphInspector.hint")}</div>
        )}
      </div>
    );
  }

  // A column of the node's own class reads by its name (pets:breedName is breedName);
  // a term, a standard predicate or another class's column as written, and one whose name another
  // row of the panel already goes by.
  const propName = (k: string): string => {
    const name = isN ? ownColumnName(selected.data as GNode, k) : null;
    return name === null || propRows.some(([r]) => r === name) ? k : name;
  };

  const headerLabel = isN
    ? t("graphInspector.nodeProperties")
    : t("graphInspector.relationshipProperties");
  const chipLabel = isN ? typeName || label : label;
  // The page of the item shown: a node's table, an edge's relationship. A node whose label reads
  // no registered table, or an edge no declared relationship backs, has no page of its own.
  const tableId = isN ? labelToTableId[label] : undefined;
  const openHref =
    tableId !== undefined
      ? entityHref("table", tableId)
      : matchedRel
        ? entityHref("relationship", matchedRel.id)
        : null;

  return (
    <div className="gf-inspector" style={{ width }}>
      <div
        className="gf-inspector-resize-handle"
        role="separator"
        aria-orientation="vertical"
        aria-label={t("graphInspector.resizePanel")}
        onMouseDown={onResizeStart}
      />
      <div className="gf-insp-header">
        <Text component="span" className="gf-insp-header-title">
          {headerLabel}
        </Text>
        <div className="gf-insp-header-actions">
          <CopySymbolButton
            text={JSON.stringify(Object.fromEntries(propRows), null, 2)}
            title={t("graphInspector.copyAll")}
            className="gf-insp-copy-all"
            testId="inspector-copy-all"
          />
          <Tip
            text={
              inspView === "json" ? t("graphInspector.showDetails") : t("graphInspector.showJson")
            }
            named
          >
            <ActionIcon
              variant="subtle"
              size="sm"
              className={`gf-insp-viewbtn ${inspView === "json" ? "active" : ""}`}
              aria-label={
                inspView === "json" ? t("graphInspector.showDetails") : t("graphInspector.showJson")
              }
              aria-pressed={inspView === "json"}
              onClick={() => setInspView(inspView === "json" ? "details" : "json")}
              data-testid="inspector-toggle-view"
            >
              <Braces size={14} />
            </ActionIcon>
          </Tip>
          <ActionIcon
            variant="subtle"
            size="sm"
            className="gf-insp-close"
            aria-label={t("graphInspector.close")}
            onClick={onClose}
            data-testid="inspector-close"
          >
            <X size={14} />
          </ActionIcon>
        </div>
      </div>

      <div className="gf-insp-chip-row">
        {isN && domainPrefix && (
          <Tip text={t("graphInspector.domain")}>
            <Badge
              variant="filled"
              radius="xl"
              className="gf-inspector-badge"
              style={{
                background: colorOverrides[domainPrefix] ?? labelColor(domainPrefix),
                color: labelTextColor(colorOverrides[domainPrefix] ?? labelColor(domainPrefix)),
              }}
            >
              {domainPrefix}
            </Badge>
          </Tip>
        )}
        <Menu
          position="bottom-start"
          withinPortal
          transitionProps={{ duration: 0 }}
          opened={showPalette}
          onChange={setShowPalette}
        >
          <Menu.Target>
            <Tip text={t("graphInspector.changeColor")} named>
              <Badge
                component="button"
                type="button"
                variant="filled"
                radius={isN ? "xl" : "sm"}
                className={isN ? "gf-inspector-badge" : "graph-rel-badge"}
                style={isN ? { background: color, cursor: "pointer" } : { cursor: "pointer" }}
                aria-label={t("graphInspector.changeColor")}
                data-testid="inspector-color-trigger"
              >
                {chipLabel}
              </Badge>
            </Tip>
          </Menu.Target>
          <Menu.Dropdown className="gf-color-palette">
            {PALETTE.map((c) => (
              <Menu.Item
                key={c}
                className="gf-color-swatch"
                aria-label={t("graphInspector.colorSwatch", { color: c })}
                aria-current={color === c ? "true" : undefined}
                style={{ background: c, outline: color === c ? "2px solid #fff" : "none" }}
                onClick={() => onColorChange(label, c)}
              />
            ))}
          </Menu.Dropdown>
        </Menu>
        {openHref && (
          <Tip
            text={isN ? t("graphInspector.openTable") : t("graphInspector.openRelationship")}
            named
          >
            <ActionIcon
              component={Link}
              to={openHref}
              variant="subtle"
              size="sm"
              aria-label={
                isN ? t("graphInspector.openTable") : t("graphInspector.openRelationship")
              }
              data-testid="inspector-open"
            >
              <ExternalLink size={14} />
            </ActionIcon>
          </Tip>
        )}
      </div>
      {selected.data.virtual && (
        <div className="gf-inspector-endpoints" data-testid="inspector-virtual">
          {t("graphInspector.virtual")}
        </div>
      )}

      {!isN && (
        <>
          <div className="gf-inspector-endpoints">
            <span
              style={{
                color:
                  colorOverrides[(selected.data as GEdge).startNode.label] ??
                  labelColor((selected.data as GEdge).startNode.label),
              }}
            >
              {(selected.data as GEdge).startNode.label || (selected.data as GEdge).start}
            </span>
            {" → "}
            <span
              style={{
                color:
                  colorOverrides[(selected.data as GEdge).endNode.label] ??
                  labelColor((selected.data as GEdge).endNode.label),
              }}
            >
              {(selected.data as GEdge).endNode.label || (selected.data as GEdge).end}
            </span>
          </div>
          {(selected.data as GEdge).junctionTable && (
            /* REQ-1586: the edge names the junction table its attributes were read from, so the
               inspector can say where the properties below came from without re-deriving it. */
            <div className="gf-insp-edge-endpoints" data-testid="inspector-junction-table">
              {t("graphInspector.junctionTable", {
                table: (selected.data as GEdge).junctionTable,
              })}
            </div>
          )}
          {matchedRel && (
            /* REQ-1586 (amended 2026-11-22): the relationship's model type, and its properties
               where it has any. */
            <Group gap={6} className="gf-insp-edge-endpoints" data-testid="inspector-rel-type">
              <Text span size="xs" c="dimmed">
                {t("relShape.label")}
              </Text>
              <RelShapeBadge shape={matchedRel.shape} table={matchedRel.viaTableName} />
              <PropBadge properties={matchedRel.properties} />
            </Group>
          )}
          {matchedRel && onSaveEdgeAlias && (
            <div className="gf-insp-alias-form">
              <TextInput
                className="gf-insp-alias-label"
                classNames={{ input: "gf-insp-alias-input" }}
                size="xs"
                label={t("graphInspector.cqlAliasLabel")}
                value={edgeCql}
                onChange={(e) => setEdgeCql(e.currentTarget.value)}
                placeholder={matchedRel.computedCypherAlias ?? (selected.data as GEdge).type}
                data-testid="inspector-cql-alias"
              />
              <TextInput
                className="gf-insp-alias-label"
                classNames={{ input: "gf-insp-alias-input" }}
                size="xs"
                label={t("graphInspector.gqlAliasLabel")}
                value={edgeGql}
                onChange={(e) => setEdgeGql(e.currentTarget.value)}
                placeholder={matchedRel.graphqlAlias ?? ""}
                data-testid="inspector-gql-alias"
              />
              <Button
                data-changes="true"
                className="gf-insp-alias-save"
                variant="default"
                size="compact-xs"
                aria-label={t("graphInspector.saveAlias")}
                loading={savingAlias}
                onClick={async () => {
                  setSavingAlias(true);
                  setAliasError("");
                  try {
                    setAliasError((await onSaveEdgeAlias(matchedRel.id, edgeCql, edgeGql)) ?? "");
                  } catch (e) {
                    setAliasError(e instanceof Error ? e.message : String(e));
                  } finally {
                    setSavingAlias(false);
                  }
                }}
                data-testid="inspector-save-alias"
              >
                {!savingAlias && <Check size={14} />}
              </Button>
              {aliasError && (
                <Text size="xs" c="red" role="alert" data-testid="inspector-alias-error">
                  {aliasError}
                </Text>
              )}
            </div>
          )}
        </>
      )}

      {inspView === "details" && (
        <div className="gf-insp-props-section">
          {isN && graphStats && (
            <>
              <div className="gf-insp-section-label">{t("graphInspector.graphStats")}</div>
              <Table className="gf-inspector-table">
                <Table.Tbody>
                  {(Object.entries(graphStats) as [string, string | number][])
                    .sort(([a], [b]) => a.localeCompare(b))
                    .map(([k, v]) => {
                      const vs = String(v);
                      return (
                        <Table.Tr key={k} className="gf-prop-row">
                          <Table.Td className="gf-prop-key">{k}</Table.Td>
                          <Table.Td className="gf-prop-val">{vs}</Table.Td>
                          <Table.Td className="gf-prop-copy-cell">
                            <CopySymbolButton
                              text={vs}
                              title={t("graphInspector.copyValue")}
                              className="gf-prop-copy"
                              testId="inspector-copy-value"
                            />
                          </Table.Td>
                        </Table.Tr>
                      );
                    })}
                </Table.Tbody>
              </Table>
            </>
          )}
          <div className="gf-insp-section-label">{t("graphInspector.properties")}</div>
          {describeError && (
            <Text size="xs" c="red" role="alert" data-testid="inspector-describe-error">
              {describeError}
            </Text>
          )}
          <Table className="gf-inspector-table">
            <Table.Tbody>
              {propRows.map(([k, v]) => {
                const vs =
                  v === null || v === undefined
                    ? ""
                    : typeof v === "object"
                      ? JSON.stringify(v)
                      : String(v);
                return (
                  <Table.Tr key={k} className="gf-prop-row">
                    <Table.Td
                      className="gf-prop-key"
                      title={isN ? (selected.data as GNode).propertyIris?.[k] : undefined}
                    >
                      {propName(k)}
                    </Table.Td>
                    <Table.Td
                      className="gf-prop-val"
                      title={isN ? (selected.data as GNode).propertyDatatypes?.[k] : undefined}
                    >
                      {vs}
                    </Table.Td>
                    <Table.Td className="gf-prop-copy-cell">
                      <CopySymbolButton
                        text={vs}
                        title={t("graphInspector.copyValue")}
                        className="gf-prop-copy"
                        testId="inspector-copy-value"
                      />
                    </Table.Td>
                  </Table.Tr>
                );
              })}
            </Table.Tbody>
          </Table>
        </div>
      )}

      {inspView === "json" && (
        <CodeMirror
          value={JSON.stringify(selected.data, null, 2)}
          extensions={[jsonLang()]}
          theme={cmTheme}
          basicSetup={{ foldGutter: true, lineNumbers: false, highlightActiveLine: false }}
          readOnly
          style={{ fontSize: 12, flex: 1, overflow: "auto" }}
        />
      )}
    </div>
  );
}
