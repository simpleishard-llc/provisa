// Copyright (c) 2026 Kenneth Stott
// Canary: a5c66ff8-7531-4422-9caf-151debb92bcf
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// The ERD: its domains, tables and relationships, drawn by the one graph (REQ-2239) in its layered
// preset. This view says what is drawn -- which domains are hidden or collapsed, what a focus names,
// what the page's filter matches, a saved layout's places -- and the graph draws it. REQ-2459: in its
// Entities view the tables whose rows are an entity are one box; it is the same diagram throughout.

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { buildErdElements, erdJson } from "./erd-model";
import type { ColumnDetail, ErdNodeDomain, ErdNodeEntity, ErdNodeTable } from "./erd-model";
import { buildEntityElements, entityNodeId, entityOfNode } from "./erd-entities";
import { erdGraph } from "./erd-graph";
import { erdFocusIds, erdSearchMarks, heldTables, narrowErd } from "./erd-focus";
import type { ErdPanelProps } from "./sections/erd-types";
import { useErdCollapseLink } from "./useErdCollapseLink";
import { useErdParameterized } from "./useErdOptions";
import { erdPlaces, standOf } from "./erd-saved-layout";
import type { LayoutArrangement } from "../../api/erdLayouts";
import { ProvisaGraph, type GraphHover, type LayeredOptions } from "../provisa-graph/ProvisaGraph";
import { ErdLineCard, ErdRelationshipCard } from "./ErdRelationshipCard";
import { ErdLineChoice } from "./ErdLineChoice";
import { GraphOptionsBar } from "../provisa-graph/GraphOptionsBar";
import { ParameterizedToggle } from "../provisa-graph/ParameterizedToggle";
import { isParameterized } from "../nativeParams";
import type { GraphPlaces } from "../provisa-graph/places";

const NO_TABLES: number[] = [];
const NO_RELATIONSHIPS: string[] = [];
const NO_ENTITIES: string[] = [];

const groupOf = (domainId: string) => `d:${domainId}`;

export function ErdPanel({
  place,
  options,
  onOptions: changeOptions,
  entities = null,
  narrowing = null,
  expanded = null,
  onExpanded,
  highlightEntities = NO_ENTITIES,
  onEntityClick,
  tables: listed,
  relationships,
  domains,
  checkedDomains,
  highlightTableIds = NO_TABLES,
  highlightRelationshipIds = NO_RELATIONSHIPS,
  search = "",
  collapsed = null,
  onCollapsed,
  opens,
  onTableClick,
  onRelationshipClick,
  savedLayout = null,
  onArrange,
  placesRef,
  onPlaces,
  layoutMenu,
  overlay,
  withdrawn,
  overCap,
}: ErdPanelProps) {
  const { t } = useTranslation();
  // REQ-2174 (amended 2026-12-05, PARAMETERIZED TABLES IN GRAPHS): parameterized tables are left
  // out unless the viewer includes them, and their relationships with them; a table the diagram
  // is centred on (a focus's, or the one whose panel is open) is always drawn. The choice is the
  // ERD's own, kept per browser apart from the other graphs' (maintainer 2026-12-21), and for the
  // place it is made in only (REQ-2459), as its other options are (useErdOptions).
  const [includeParameterized, setIncludeParameterized] = useErdParameterized(place);
  const tables = useMemo(
    () =>
      includeParameterized
        ? listed
        : listed.filter((tb) => !isParameterized(tb) || highlightTableIds.includes(tb.id)),
    [listed, includeParameterized, highlightTableIds],
  );
  const hiddenParameterized = listed.length - tables.length;
  // REQ-2174 (amended 2026-12-24): the option is drawn only where the diagram has one, its box on or
  // off; a table of a domain the page's filter leaves out is not in the diagram.
  const heldParameterized = useMemo(
    () => listed.some((tb) => isParameterized(tb) && (checkedDomains?.has(tb.domainId) ?? true)),
    [listed, checkedDomains],
  );
  const { view, columnDetail, edgeRouting, gridSnap, showOrphans } = options;
  const [collapsedDomains, setCollapsedDomains] = useState<Set<string>>(new Set());
  const [expandedEntities, setExpandedEntities] = useState<Set<string>>(new Set());
  // REQ-2189: a saved layout chosen brings what it collapses (its options, the page's); its places are
  // stood after the automatic layout, with what was moved since over them.
  const [appliedLayout, setAppliedLayout] = useState<LayoutArrangement | null>(null);
  if (savedLayout !== appliedLayout) {
    setAppliedLayout(savedLayout);
    if (savedLayout !== null) {
      setCollapsedDomains(
        new Set(savedLayout.domains.filter((d) => d.collapsed).map((d) => d.domainId)),
      );
      setExpandedEntities(
        new Set(savedLayout.entities.filter((e) => e.expanded).map((e) => e.name)),
      );
    }
  }
  const places = useMemo(
    () => (appliedLayout === null ? null : standOf(appliedLayout)),
    [appliedLayout],
  );
  // Domains to hide, from the host page's domain filter (not the panel's own state).
  const hiddenDomains = useMemo(() => {
    if (!checkedDomains) return new Set<string>();
    const hidden = new Set<string>();
    for (const tb of tables) if (!checkedDomains.has(tb.domainId)) hidden.add(tb.domainId);
    return hidden;
  }, [tables, checkedDomains]);

  // What is drawn, in the view on: the drawing and the exported data are both read from it.
  const elementsAt = useCallback(
    (detail: ColumnDetail) => {
      const all =
        view === "entities" && entities !== null
          ? buildEntityElements({
              tables,
              relationships,
              domains,
              collapsedDomains,
              hiddenDomains,
              columnDetail: detail,
              entities,
              expanded: expandedEntities,
            })
          : buildErdElements(
              tables,
              relationships,
              domains,
              collapsedDomains,
              hiddenDomains,
              detail,
            );
      return narrowing === null ? all : narrowErd(all, narrowing, tables);
    },
    [
      view,
      entities,
      tables,
      relationships,
      domains,
      collapsedDomains,
      hiddenDomains,
      expandedEntities,
      narrowing,
    ],
  );
  const elements = useMemo(() => elementsAt("all"), [elementsAt]);
  const graph = useMemo(() => erdGraph(elements, tables), [elements, tables]);

  const focused = useMemo(
    () => erdFocusIds(graph, highlightTableIds, highlightRelationshipIds, highlightEntities),
    [graph, highlightTableIds, highlightRelationshipIds, highlightEntities],
  );
  const filter = useMemo(
    () => erdSearchMarks(graph, search, place === "relationships" ? "relationships" : "tables"),
    [graph, search, place],
  );
  const [highlighted, setHighlighted] = useState<number[]>([]);
  const onFocused = useCallback((held: string[]) => {
    const next = heldTables(held);
    setHighlighted((before) => (before.join(",") === next.join(",") ? before : next));
  }, []);

  // The host's handlers, read when a click comes: the diagram is not rebuilt when they change.
  const clicks = useRef({ onTableClick, onRelationshipClick, onEntityClick, onArrange });
  useEffect(() => {
    clicks.current = { onTableClick, onRelationshipClick, onEntityClick, onArrange };
  }, [onTableClick, onRelationshipClick, onEntityClick, onArrange]);
  const arrange = useCallback(() => clicks.current.onArrange?.(), []);

  const graphOptions: LayeredOptions = {
    detail: columnDetail,
    routing: edgeRouting,
    gridSnap,
    showOrphans,
  };
  /** An option the reader set: an edit of the arrangement. */
  const setOptions = (change: Partial<LayeredOptions>) => {
    changeOptions({
      ...(change.detail !== undefined ? { columnDetail: change.detail } : {}),
      ...(change.routing !== undefined ? { edgeRouting: change.routing } : {}),
      ...(change.gridSnap !== undefined ? { gridSnap: change.gridSnap } : {}),
      ...(change.showOrphans !== undefined ? { showOrphans: change.showOrphans } : {}),
    });
    clicks.current.onArrange?.();
  };

  /** The relationships a line draws: one in Tables, each of those it stands for in Entities. None
   * for a line no longer drawn. */
  const relationshipsOf = (edgeId: string) => {
    const drawn = elements.edges.find((e) => e.data.id === edgeId)?.data;
    if (drawn === undefined) return [];
    const ids = drawn.relationshipIds ?? [drawn.relationshipId];
    return ids.flatMap((id) => relationships.find((r) => String(r.id) === id) ?? []);
  };
  /** A line's card is its relationship's -- the one a click on it opens; a table's, the graph's. */
  const hoverCard = (h: GraphHover) => {
    if (h.kind === "node") return undefined;
    const of = relationshipsOf(h.id);
    // The line hovered just before the diagram was drawn again without it: no card.
    if (of.length === 0) return null;
    return of.length === 1 ? (
      <ErdRelationshipCard relationship={of[0]} tables={tables} />
    ) : (
      <ErdLineCard relationships={of} />
    );
  };
  /** Whether a click on a box opens its panel for this reader (useErdOpens): an entity's, a
   * table's; a domain's toggles it and opens nothing. */
  const nodeOpens = (data: (key: string) => unknown) => {
    if (typeof data("entity") === "string") return opens.entities;
    const table = tables.find((tb) => tb.id === data("tableId"));
    return table !== undefined && opens.table(table);
  };
  // REQ-2459: a line drawing several relationships asks which of them to open.
  const [choosing, setChoosing] = useState<string | null>(null);
  const choices = choosing === null ? [] : relationshipsOf(choosing);
  const openLine = (edgeId: string) => {
    const of = relationshipsOf(edgeId);
    if (of.length > 1) setChoosing(edgeId);
    else if (of.length === 1) {
      setChoosing(null);
      clicks.current.onRelationshipClick?.(String(of[0].id));
    }
  };

  // The domains drawn, by the graph's group ids.
  const allDomainIds = [...new Set(tables.map((tb) => tb.domainId))];
  const visibleDomainIds = allDomainIds.filter((id) => !hiddenDomains.has(id));
  const collapsedGroups = useMemo(
    () => new Set([...collapsedDomains].map(groupOf)),
    [collapsedDomains],
  );
  const setCollapsedGroups = useCallback((next: Set<string>) => {
    setCollapsedDomains(new Set([...next].map((id) => id.slice(2))));
  }, []);
  useErdCollapseLink(
    collapsed,
    onCollapsed,
    visibleDomainIds,
    collapsedDomains,
    setCollapsedDomains,
  );
  // REQ-2459: the entities drawn, each expanded and collapsed by its box's own control.
  const boxes = useMemo(
    () =>
      elements.nodes
        .map((n) => n.data)
        .filter((d): d is ErdNodeEntity => d.type === "entity")
        // An entity whose hub alone the reader has holds no table to expand to.
        .filter((d) => d.tables.length > 0)
        .map((d) => ({ id: d.id, name: d.name, expanded: d.expanded })),
    [elements],
  );
  useErdCollapseLink(
    expanded,
    onExpanded,
    boxes.map((b) => b.name),
    expandedEntities,
    setExpandedEntities,
  );
  const toggleBox = useCallback(
    (id: string) => {
      const name = entityOfNode(id);
      if (name === null) return;
      arrange();
      setExpandedEntities((before) => {
        const next = new Set(before);
        if (!next.delete(name)) next.add(name);
        return next;
      });
    },
    [arrange],
  );
  // Collapse all and Expand all are of the domains and the entities both.
  const everyCollapsed = useMemo(
    () => new Set([...collapsedGroups, ...boxes.filter((b) => !b.expanded).map((b) => b.id)]),
    [collapsedGroups, boxes],
  );
  const setEveryCollapsed = (next: ReadonlySet<string>) => {
    setCollapsedGroups(new Set([...next].filter((id) => entityOfNode(id) === null)));
    if (boxes.length > 0)
      setExpandedEntities(new Set(boxes.filter((b) => !next.has(b.id)).map((b) => b.name)));
  };

  // REQ-2189: what a save reads off the canvas.
  const graphPlacesRef = useRef<(() => GraphPlaces | null) | null>(null);
  useEffect(() => {
    if (!placesRef) return;
    placesRef.current = () => {
      const read = graphPlacesRef.current?.() ?? null;
      return read === null ? null : erdPlaces(read, options, collapsedDomains);
    };
    onPlaces?.();
  }, [placesRef, onPlaces, options, collapsedDomains]);

  // REQ-524: the diagram as data -- built by the same function the ERD draws from, with the
  // panel's current collapse/hide/detail state, so it describes exactly what is drawn.
  const exportData = useCallback(
    () => erdJson(elementsAt(columnDetail)),
    [elementsAt, columnDetail],
  );

  return (
    <div
      data-testid="erd-panel"
      data-highlighted={highlighted.join(",")}
      style={{ height: "100%", display: "flex", flexDirection: "column", overflow: "hidden" }}
    >
      <ProvisaGraph
        graph={graph}
        preset="layered"
        testId="erd"
        exportName="erd"
        remember={`erd.${place}`}
        exportData={exportData}
        options={graphOptions}
        collapsed={collapsedGroups}
        onCollapsedChange={setCollapsedGroups}
        boxes={boxes}
        onToggleBox={toggleBox}
        onNodeClick={(_id, data) => {
          const entity = data("entity");
          if (typeof entity === "string") {
            if (opens.entities) clicks.current.onEntityClick?.(entity);
            return;
          }
          const table = tables.find((tb) => tb.id === data("tableId"));
          if (table && opens.table(table)) clicks.current.onTableClick(table.id, table.tableName);
        }}
        onEdgeClick={opens.relationships ? openLine : undefined}
        opens={(kind, id, data) =>
          kind === "edge" ? opens.relationships && relationshipsOf(id).length > 0 : nodeOpens(data)
        }
        hoverCard={hoverCard}
        focused={focused}
        onFocused={onFocused}
        filter={filter}
        places={places}
        placesRef={graphPlacesRef}
        onPlaces={onPlaces}
        onArrange={arrange}
        overlay={
          choices.length > 1 ? (
            <>
              <ErdLineChoice
                relationships={choices}
                onChoose={(id) => {
                  setChoosing(null);
                  clicks.current.onRelationshipClick?.(id);
                }}
                onClose={() => setChoosing(null)}
              />
              {overlay}
            </>
          ) : (
            overlay
          )
        }
        hint={t("provisaGraph.hint")}
        capped={overCap === undefined ? undefined : { kind: "erd", hint: overCap }}
        header={
          <GraphOptionsBar
            testId="erd"
            tourId="rels-erd-modal"
            lead={
              <>
                {layoutMenu}
                <ParameterizedToggle
                  testId="erd"
                  held={heldParameterized}
                  include={includeParameterized}
                  onChange={setIncludeParameterized}
                  hidden={hiddenParameterized}
                />
              </>
            }
            showWithdrawn={withdrawn}
            options={graphOptions}
            onOptions={setOptions}
            groupIds={[...visibleDomainIds.map(groupOf), ...boxes.map((b) => entityNodeId(b.name))]}
            collapsed={everyCollapsed}
            onCollapsedChange={(next) => {
              arrange();
              setEveryCollapsed(next);
            }}
            help={{
              title: t("erdModal.title"),
              text: view === "entities" ? t("erdModal.hintEntities") : t("erdModal.hint"),
              docs: "configuration/#relationships",
            }}
          />
        }
      />
    </div>
  );
}

export type { ErdNodeDomain, ErdNodeTable };
