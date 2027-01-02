// Copyright (c) 2026 Kenneth Stott
// Canary: 9c4f1a62-7e3b-4d85-a2c0-6b8e3f1d7a49
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2174 (amended 2026-10-28; 2026-11-07): the graph's 2D view, the lane diagram (laneDiagram.ts),
// drawn by the one graph (REQ-2239) in its lanes preset: products to terms left to right, products,
// tables and columns sorted by the lane on their left, each term level with its column (amended
// 2026-11-11); each term on its own row, the links between terms (rank links and the others, named
// by their type) run beside the term lane. A click picks a node (the detail panel), a hover shows
// its card, a "+N columns" node expands in place; the diagram copies as Mermaid text. A card holds the node's facts with links to
// their pages, and stays while the pointer is on it.

import { useCallback, useMemo } from "react";
import { useTranslation } from "react-i18next";
import type { CameraCommand } from "../../pages/tables/profile3d/Stage3D";
import type { TermRole } from "../../api/glossary";
import type { GraphHover } from "./graphScene";
import { classCards, hoverBody } from "./hoverBody";
import { MoreFacts } from "./nodeFacts";
import {
  LANES,
  SECTIONS,
  connectedTo,
  laneMermaid,
  type Lane,
  type LaneDiagram,
  type Section,
} from "./laneDiagram";
import type { SourcesByEntity } from "./entitySources";
import { ProvisaGraph } from "../provisa-graph/ProvisaGraph";
import type { LanesOptions } from "../provisa-graph/lanes";
import { laneGraph } from "./laneGraph";
import type { EntityKind } from "../../api/entities";
import type { GroundingEdge } from "../../api/glossary";

export function LaneStage({
  diagram,
  sources,
  selected,
  setSelected,
  hover,
  setHover,
  onMore,
  command,
  opensOn = null,
  remember,
  exportName,
  testId,
  bare = false,
}: {
  diagram: LaneDiagram;
  /** The entities' confirmed sources (REQ-2459): what a line's card calls it. Null: not read. */
  sources: SourcesByEntity | null;
  selected: string | null;
  setSelected: (id: string) => void;
  hover: GraphHover | null;
  setHover: (h: GraphHover | null) => void;
  /** A "+N columns" node was clicked: its table's columns are drawn one by one. */
  onMore: (table: string) => void;
  command: CameraCommand | null;
  /** The focus the diagram is drawn round: it opens, and Reset view comes back, with it in view. */
  opensOn?: string | null;
  /** REQ-2239: what its view is remembered as (ProvisaGraph). */
  remember?: string;
  /** The view's name, which a downloaded image takes (REQ-2239). */
  exportName: string;
  testId: string;
  /** A glance only (a card): no controls, legend or hint. */
  bare?: boolean;
}) {
  const { t } = useTranslation();
  const laneTitle = useCallback((l: Lane) => t(`graph3d.lane_${l}`), [t]);
  const moreLabel = useCallback((count: number) => t("graph3d.moreColumns", { count }), [t]);
  const entityLabel = useCallback((kind: EntityKind) => t(`termEntity.kind_${kind}`), [t]);
  const groundingName = useCallback((g: GroundingEdge) => t(`glossaryTab.groundingEdge_${g}`), [t]);
  const roleLabel = useCallback((role: TermRole) => t(`glossaryTab.role_${role}`), [t]);
  const graph = useMemo(
    () => laneGraph(diagram, moreLabel, entityLabel, groundingName, roleLabel),
    [diagram, moreLabel, entityLabel, groundingName, roleLabel],
  );
  const keyNodes = useMemo(() => classCards(diagram.graph), [diagram]);
  // REQ-2459 (amended 2026-12-24): the tables, and their columns, by what they are to the entity.
  const sectionTitle = useCallback(
    (s: Section) => {
      const { entities } = diagram;
      if (s === "source" && entities.length === 1)
        return t("graph3d.section_sourceOf", { entity: entities[0] });
      return t(
        s === "reference" && entities.length > 1
          ? "graph3d.section_referenceMany"
          : `graph3d.section_${s}`,
      );
    },
    [t, diagram],
  );
  const lanes = useMemo<LanesOptions>(
    () => ({
      lanes: LANES.map((l) => ({ id: l, title: laneTitle(l) })),
      beside: "term",
      sections: SECTIONS.map((s) => ({ id: s, title: sectionTitle(s) })),
      tight: bare,
    }),
    [laneTitle, sectionTitle, bare],
  );
  const neighbourhood = useCallback((id: string) => connectedTo(diagram, id), [diagram]);
  // A "+N columns" node's line is no edge of the graph: it has no card.
  const edgeHasCard = useCallback(
    (id: string) => diagram.graph.edges.some((e) => e.id === id),
    [diagram],
  );
  const hoverCard = (h: GraphHover) => {
    const more = diagram.more.find((m) => m.id === h.id);
    return more ? (
      <>
        <b>{moreLabel(more.count)}</b>
        <MoreFacts columns={more.columns} testId={`${testId}-tip-facts`} />
      </>
    ) : (
      hoverBody(diagram.graph, h, t, sources, {
        data: diagram.data,
        testId: `${testId}-tip-facts`,
      })
    );
  };
  return (
    <div className="p3d-stage g3d-lanes" data-ready>
      <ProvisaGraph
        graph={graph}
        preset="lanes"
        lanes={lanes}
        testId={testId}
        ariaLabel={t("graph3d.lanesLabel")}
        exportName={exportName}
        bare={bare}
        selected={selected}
        onNodeClick={(id) => setSelected(id)}
        onMore={(_id, data) => onMore(data("table") as string)}
        hover={hover}
        onHover={setHover}
        neighbourhood={neighbourhood}
        edgeHasCard={edgeHasCard}
        hoverCard={hoverCard}
        keyNodes={keyNodes}
        command={command}
        opensOn={opensOn}
        remember={remember}
        copy={{
          label: t("graph3d.copyMermaid"),
          done: t("graph3d.mermaidCopied"),
          text: () => laneMermaid(diagram, laneTitle, moreLabel, sectionTitle, groundingName),
          testId: `${testId}-mermaid`,
        }}
        hint={t("provisaGraph.hint")}
      />
    </div>
  );
}
