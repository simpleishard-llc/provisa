// Copyright (c) 2026 Kenneth Stott
// Canary: c403075e-49f3-4d80-8c56-f86a78eddbc7
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2174: the graph's side panel -- the picked node, what it is and its connections, and how many
// of each kind are drawn.

import { useMemo, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { Anchor, Button, Group, Text } from "@mantine/core";
import { Link } from "react-router-dom";
import { ClampedDetail } from "../../pages/data-products/ClampedDetail";
import { BreakableName } from "../list/BreakableName";
import { edgesOf, type GraphData, type GraphNode } from "./graphModel";
import type { GraphHover } from "./graphScene";
import {
  bindingSources,
  edgeText,
  rolesText,
  sourceColumnNode,
  type SourcesByEntity,
} from "./entitySources";
import { useIsHere } from "./useIsHere";
import { NodeFacts } from "./nodeFacts";
import { nodeHref } from "./nodeHref";
import { kindKey, shownKinds } from "./nodeLook";
import { TableActions } from "./TableActions";

/** One thing the picked node joins: its name, a link to its page (its name alone where that page is
 * the address shown), and what joins them. */
interface Connection {
  key: string;
  node: GraphNode;
  arrow: "→" | "←";
  text: string;
  hover: GraphHover;
  paths?: number;
}

function ConnectionRow({
  row,
  setHover,
  testId,
}: {
  row: Connection;
  setHover: (h: GraphHover | null) => void;
  testId: string;
}) {
  const { t } = useTranslation();
  const isHere = useIsHere();
  const to = nodeHref(row.node);
  const shared = {
    onMouseEnter: () => setHover(row.hover),
    onMouseLeave: () => setHover(null),
    "data-testid": `${testId}-link-${row.key}`,
  };
  const body = (
    <>
      <span className="p3d-row-name is-wrap">
        {row.arrow}
        {"\u00a0"}
        <BreakableName name={row.node.label} />
        <small>{row.text}</small>
      </span>
      {(row.paths ?? 1) > 1 && (
        <span className="p3d-num">{t("graph3d.paths", { count: row.paths })}</span>
      )}
    </>
  );
  return isHere(to) ? (
    <div className="p3d-row p3d-row-compact" style={{ cursor: "default" }} {...shared}>
      {body}
    </div>
  ) : (
    <Link to={to} className="p3d-row p3d-row-compact" {...shared}>
      {body}
    </Link>
  );
}

export function GraphDetail({
  graph,
  data,
  sources,
  onMap,
  selected,
  setHover,
  expanded,
  folds,
  flat,
  toggleExpanded,
  onFocus,
  actionsOf,
  testId,
}: {
  graph: GraphData;
  data: GraphData;
  /** The entities' confirmed sources (REQ-2459, amended 2026-12-24); null while not read. */
  sources: SourcesByEntity | null;
  /** This is the entity map's panel. */
  onMap: boolean;
  selected: string | null;
  setHover: (h: GraphHover | null) => void;
  expanded: ReadonlySet<string>;
  /** Whether a table's columns fold into it (and so can be shown on asking). */
  folds: boolean;
  /** Drawn in 2D: the shown list takes the 2D canvas's colours, else the 3D scene's. */
  flat: boolean;
  toggleExpanded: (id: string) => void;
  onFocus: (id: string) => void;
  /** What the view offers of the picked node, under what it is (the Entities map's search for
   * a record of an entity, REQ-2450). */
  actionsOf?: (node: GraphNode) => ReactNode;
  testId: string;
}) {
  const { t } = useTranslation();
  const node = graph.nodes.find((n) => n.id === selected);
  const isHere = useIsHere();
  // REQ-2459 (amended 2026-12-24): an entity's columns are listed in two groups, its sources, each
  // by its role, then what refers to it; everything else it joins comes before them.
  const own = node ? sources?.get(node.id)?.named : undefined;
  const joined: Connection[] = [];
  const feeding: Connection[] = [];
  const referring: Connection[] = [];
  for (const e of node ? edgesOf(graph, node.id) : []) {
    // An edge drawn joins two nodes drawn: each connection is a link to the thing it joins, on that
    // thing's page.
    const out = e.a === (node as GraphNode).id;
    const other = graph.nodes.find((n) => n.id === (out ? e.b : e.a)) as GraphNode;
    const fed = out ? bindingSources(e, sources) : null;
    const group = fed === null ? joined : fed.length > 0 ? feeding : referring;
    group.push({
      key: e.id,
      node: other,
      arrow: out ? "→" : "←",
      text: edgeText(t, e, sources),
      hover: { kind: "edge", id: e.id },
      paths: e.paths,
    });
  }
  // A source column bound to another term (an attribute's) has no line to the entity: it is listed
  // where it is drawn.
  const listed = new Set(feeding.map((c) => c.node.id));
  for (const s of own ?? []) {
    const id = sourceColumnNode(s);
    const column = graph.nodes.find((n) => n.id === id);
    if (column === undefined || listed.has(id)) continue;
    listed.add(id);
    feeding.push({
      key: `source:${id}`,
      node: column,
      arrow: "→",
      text: rolesText(
        t,
        (own ?? []).filter((x) => sourceColumnNode(x) === id),
      ),
      hover: { kind: "node", id },
    });
  }
  const groups = [
    { key: "joined", title: null, rows: joined },
    { key: "sources", title: t("graph3d.section_source"), rows: feeding },
    { key: "references", title: t("graph3d.section_reference"), rows: referring },
  ].filter((g) => g.rows.length > 0);
  // A table expands to its other columns, offered only when it has columns beyond those drawn:
  // those its graph read (folded into it, or one node of those tied to no term; REQ-2174, amended
  // 2026-11-07), or those its read counted (a term's graph reads only the columns its terms
  // reach). Expanded, it collapses them.
  const hasColumns = node?.type === "table" && (expanded.has(node.id) || hasMore(node));
  function hasMore(table: GraphNode): boolean {
    const of = (g: GraphData) => g.nodes.filter((n) => n.parent === table.id && !n.folded);
    if (graph.nodes.some((n) => n.folded && n.parent === table.id)) return true;
    const drawnColumns = of(graph).filter((n) => n.type === "column").length;
    const read = folds ? of(data).filter((n) => n.type === "column").length : 0;
    return Math.max(read, table.columns ?? 0) > drawnColumns;
  }
  // Each kind drawn, named and coloured as the canvas of this view draws it, with how many.
  const counts = useMemo(() => shownKinds(graph.nodes, flat), [graph, flat]);
  return (
    <div className="p3d-detail">
      {node && (
        <section data-testid={`${testId}-detail`} aria-live="polite">
          <div className="p3d-col-head">
            {/* The thing itself, on its own page; Back returns to the graph. */}
            <h4>
              {isHere(nodeHref(node)) ? (
                node.label
              ) : (
                <Anchor component={Link} to={nodeHref(node)} data-testid={`${testId}-title-link`}>
                  {node.label}
                </Anchor>
              )}
            </h4>
            <span className="p3d-kind">{t(kindKey(node))}</span>
          </div>
          {node.definition && (
            <ClampedDetail testId={`${testId}-definition`}>
              <Text size="xs" c="dimmed">
                {node.definition}
              </Text>
            </ClampedDetail>
          )}
          {/* REQ-2174: what the node is, each name a link to its page. */}
          <NodeFacts node={node} data={data} onMap={onMap} testId={`${testId}-facts`} />
          {actionsOf?.(node)}
          {node.unlinkedTables && (
            <Text size="xs" c="orange" data-testid={`${testId}-unlinked-tables`}>
              {t("graph3d.unlinkedTables", { tables: node.unlinkedTables.join(", ") })}
            </Text>
          )}
          {groups.map((g) => (
            <div key={g.key} data-testid={`${testId}-group-${g.key}`}>
              {g.title !== null && <h5 className="p3d-section-title">{g.title}</h5>}
              <div className="p3d-list">
                {g.rows.map((row) => (
                  <ConnectionRow key={row.key} row={row} setHover={setHover} testId={testId} />
                ))}
              </div>
            </div>
          ))}
          <Group gap="xs">
            <Button
              size="xs"
              variant="default"
              onClick={() => onFocus(node.id)}
              data-testid={`${testId}-zoom`}
            >
              {t("graph3d.zoomTo")}
            </Button>
            {node.type === "table" && <TableActions node={node} testId={testId} />}
            {hasColumns && (
              <Button
                size="xs"
                variant="default"
                onClick={() => toggleExpanded(node.id)}
                data-testid={`${testId}-columns`}
              >
                {expanded.has(node.id) ? t("graph3d.foldColumns") : t("graph3d.showColumns")}
              </Button>
            )}
          </Group>
        </section>
      )}
      <section>
        <h5 className="p3d-section-title">{t("graph3d.shown")}</h5>
        <div className="p3d-list">
          {counts.map(({ key, colour, count }) => (
            <div
              key={key}
              className="p3d-row p3d-row-compact"
              data-testid={`${testId}-shown-${key}`}
            >
              <span className="p3d-row-name is-wrap">
                <i className="p3d-dot" style={{ background: colour }} />
                <BreakableName name={t(key)} />
              </span>
              <span className="p3d-num">{count}</span>
            </div>
          ))}
        </div>
      </section>
      <p className="p3d-note">{t(folds ? "graph3d.note" : "graph3d.noteUnfolded")}</p>
    </div>
  );
}
