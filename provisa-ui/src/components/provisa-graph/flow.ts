// Copyright (c) 2026 Kenneth Stott
// Canary: 4c8e2a71-9d36-4f05-b1e7-3a6d0c5f9b82
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2239 (amended 2026-11-27: lineage works like the 2D ontology graph), REQ-1665: the flow
// preset, lineage's. ELK lays the graph out in layers left to right, the read order of lineage,
// each group laid out with its nodes as one column of them (a relation's fields stacked in the
// order the view gives). What no line reaches -- a group none of whose nodes has a line, a node with
// none -- is packed under the laid-out part to the pane's shape, as the layered preset packs its
// orphans: ELK's component packing does not apply inside a hierarchy, so it would stack them all
// in one tall column.

import { packBoxes } from "./arrange";
import type { Core } from "./core";
import { PROVISA_ELK } from "./elkLayout";
import { elkWorker } from "./elkWorker";
import { GROUP_PAD, groupSizeOptions, textWidth } from "./model";
import { SIZE } from "./tokens";

/** The space between two things packed under the laid-out part, and above them. */
const PACK_GAP = 24;

/** A group's ELK options: its nodes one column, in the view's order, with room for its title. */
const GROUP_OPTIONS = {
  "elk.padding": `[top=30,left=${GROUP_PAD},bottom=${GROUP_PAD},right=${GROUP_PAD}]`,
  "elk.separateConnectedComponents": "false",
  "elk.spacing.nodeNode": "6",
  "elk.layered.spacing.nodeNodeBetweenLayers": "40",
  "elk.layered.nodePlacement.strategy": "SIMPLE",
};

/** The least space between two layers, and the room an arrowhead takes at a line's end. */
const LAYER_GAP = 72;
const ARROW_ROOM = 12;
/** An edge label's text background padding (stylesheet ``text-background-padding``). */
const LABEL_PAD = 2;

/** REQ-2239: the space between layers, so the widest of the lines' ``labels`` -- lineage names
 * each transform on its line -- stands clear of the nodes at both its ends. */
export function layerGap(labels: string[]): number {
  const widest = Math.max(0, ...labels.map((l) => textWidth(l, SIZE.edgeLabel)));
  return Math.max(LAYER_GAP, Math.ceil(widest + 2 * LABEL_PAD + 2 * ARROW_ROOM));
}

/** REQ-2368 (the aim is 5000 nodes): the layered options that keep a large graph's layout fast.
 * Measured on a 1000-node lineage graph: NETWORK_SIMPLEX placement, full thoroughness, model order
 * kept and a full hierarchical sweep took 43 s; Brandes-Koepf placement, one crossing-minimisation
 * pass, no model order and a low sweepiness lay it out in under 2 s, its lines and labels on the
 * same nodes. */
export const FLOW_SCALE_OPTIONS = {
  "elk.layered.nodePlacement.strategy": "BRANDES_KOEPF",
  "elk.layered.thoroughness": "1",
  "elk.layered.considerModelOrder.strategy": "NONE",
  "elk.layered.crossingMinimization.hierarchicalSweepiness": "0.1",
} as const;

/** The flow layout of ``eles``, its layers ``gap`` apart (layerGap), laid out in a Web Worker
 * (elkWorker) so the page never freezes. */
export function flowLayout(eles: unknown, gap: number) {
  return {
    name: PROVISA_ELK,
    animate: false,
    fit: false,
    eles,
    workerFactory: elkWorker,
    // A group keeps at least its title's width (groupMinWidth, on its data as ``minW``).
    nodeLayoutOptions: (n: { isParent(): boolean; data(k: string): unknown }) =>
      n.isParent() ? { ...GROUP_OPTIONS, ...groupSizeOptions(n.data("minW") as number) } : {},
    elk: {
      algorithm: "layered",
      "elk.direction": "RIGHT",
      "elk.hierarchyHandling": "INCLUDE_CHILDREN",
      // Room between layers for a line's label: lineage names each transform on its line.
      "elk.layered.spacing.nodeNodeBetweenLayers": String(gap),
      "elk.spacing.nodeNode": "20",
      "elk.layered.crossingMinimization.strategy": "LAYER_SWEEP",
      ...FLOW_SCALE_OPTIONS,
    },
  };
}

/** What of the core the flow preset reads and moves. */
interface FlowNode {
  id(): string;
  parent(): FlowEles & { id(): string; empty(): boolean; children(): FlowEles };
  children(): FlowEles;
  position(): { x: number; y: number };
  height(): number;
  isOrphan(): boolean;
  isParent(): boolean;
  ancestors(): ArrayLike<FlowNode>;
  descendants(): FlowEles;
  union(other: FlowEles | FlowNode): FlowEles;
  shift(by: { x: number; y: number }): void;
}
interface Box {
  x1: number;
  y1: number;
  x2: number;
  y2: number;
  w: number;
  h: number;
}
interface FlowEles {
  forEach(fn: (n: FlowNode) => void): void;
  boundingBox(o: object): Box;
  shift(by: { x: number; y: number }): void;
}
interface FlowCore {
  nodes(selector?: string): FlowEles;
  edges(): { forEach(fn: (e: { source(): FlowNode; target(): FlowNode }) => void): void };
  getElementById(id: string): FlowNode & FlowEles;
  batch(fn: () => void): void;
}

/** The group ``n`` is drawn in at the top, or ``n`` itself when it is in none: its ancestors run
 * outward, the outermost last. */
function topId(n: FlowNode): string {
  const outward = n.ancestors();
  return outward.length > 0 ? outward[outward.length - 1].id() : n.id();
}

/** The top-level things of the graph -- groups, and nodes in no group -- split by whether a line
 * reaches them (or one of a group's nodes). */
export function flowParts(core: Core): { laid: string[]; isolated: string[] } {
  const cy = core as unknown as FlowCore;
  const reached = new Set<string>();
  cy.edges().forEach((e) => {
    for (const end of [e.source(), e.target()]) reached.add(topId(end));
  });
  const laid: string[] = [];
  const isolated: string[] = [];
  cy.nodes().forEach((n) => {
    if (n.isOrphan()) (reached.has(n.id()) ? laid : isolated).push(n.id());
  });
  return { laid, isolated };
}

/** Each of ``ids`` (laid out already, each a group with its nodes or a lone node) moved, whole,
 * under what is laid out, packed to a pane of ``aspectRatio``. */
export function packUnder(core: Core, ids: string[], aspectRatio: number): void {
  if (ids.length === 0) return;
  const cy = core as unknown as FlowCore;
  const outside = new Set(ids);
  const boxOf = (id: string) => {
    const n = cy.getElementById(id);
    return n.union(n.descendants()).boundingBox({});
  };
  // The extent of what stays where ELK put it.
  let above: { x1: number; y2: number } | null = null;
  cy.nodes().forEach((n) => {
    if (outside.has(topId(n))) return;
    const bb = n.union(n.descendants()).boundingBox({});
    above = above
      ? { x1: Math.min(above.x1, bb.x1), y2: Math.max(above.y2, bb.y2) }
      : { x1: bb.x1, y2: bb.y2 };
  });
  const boxes = ids.map((id) => {
    const bb = boxOf(id);
    return { id, w: bb.w, h: bb.h, x1: bb.x1, y1: bb.y1 };
  });
  const at = packBoxes(boxes, aspectRatio, PACK_GAP);
  const top = above as { x1: number; y2: number } | null;
  const x0 = top ? top.x1 : 0;
  const y0 = top ? top.y2 + PACK_GAP : 0;
  cy.batch(() => {
    for (const b of boxes) {
      // packBoxes places every box it is given.
      const to = at.get(b.id);
      if (!to) throw new Error(`packUnder: ${b.id} was not packed`);
      const n = cy.getElementById(b.id);
      // A group's place is its nodes': it moves with them.
      const movable = n.isParent() ? n.descendants() : n;
      movable.shift({ x: x0 + to.x - b.x1, y: y0 + to.y - b.y1 });
    }
  });
}

/** The gap between two nodes of a group, as ELK spaces them (GROUP_OPTIONS). */
const GROUP_NODE_GAP = 6;

/** Each group's fold node (``kind: "more"``: the nodes it stands for are not drawn) moved under the
 * group's other nodes: it has no line, so ELK may put it anywhere in the group's column. */
export function foldsLast(core: Core): void {
  const cy = core as unknown as FlowCore;
  cy.batch(() =>
    cy.nodes('[kind = "more"]').forEach((fold) => {
      const group = fold.parent();
      if (group.empty()) return;
      let bottom = -Infinity;
      group.children().forEach((n) => {
        if (n.id() !== fold.id()) bottom = Math.max(bottom, n.position().y + n.height() / 2);
      });
      if (bottom === -Infinity) return;
      const at = fold.position();
      fold.shift({ x: 0, y: bottom + GROUP_NODE_GAP + fold.height() / 2 - at.y });
    }),
  );
}

/** What of an edge labelsAtTargets reads and styles. */
interface FlowEnd {
  position(): { x: number; y: number };
  width(): number;
  height(): number;
}
interface FlowEdge {
  data(k: string): unknown;
  source(): FlowEnd;
  target(): FlowEnd;
  style(s: Record<string, unknown>): void;
}

type Pt = { x: number; y: number };

/** Where the straight line from ``from``'s centre to ``to``'s centre leaves ``from``'s box. */
function sideOf(from: FlowEnd, to: FlowEnd): Pt {
  const a = from.position();
  const b = to.position();
  const dx = b.x - a.x;
  const dy = b.y - a.y;
  const k = Math.min(
    dx === 0 ? Infinity : from.width() / 2 / Math.abs(dx),
    dy === 0 ? Infinity : from.height() / 2 / Math.abs(dy),
  );
  return { x: a.x + k * dx, y: a.y + k * dy };
}

/** REQ-2239: each line's transform drawn on that line, beside the field it makes. The stylesheet
 * draws a label at the line's middle and nudges it up or down by a hash of its text; in a flow two
 * lines leaving one field for neighbouring fields run a few pixels apart there, so the nudge put a
 * transform on its neighbour's line (UPPER read as the plain copy's, 2026-11-29). Here each label
 * is moved along its own straight line, from the middle to the arrowhead's end, far enough back
 * that the text stands clear of the arrow (ARROW_ROOM across the layers, the room layerGap
 * leaves) and never past the middle, so it stays on its line and nearer the field it makes. */
export function labelsAtTargets(core: Core): void {
  const cy = core as unknown as { edges(): { forEach(fn: (e: FlowEdge) => void): void } };
  cy.edges().forEach((e) => {
    const label = String(e.data("label") ?? "");
    const s = sideOf(e.source(), e.target());
    const t = sideOf(e.target(), e.source());
    const length = Math.hypot(t.x - s.x, t.y - s.y);
    if (length === 0) return; // the two fields touch: no line is drawn to carry a label
    const across = Math.abs(t.x - s.x);
    // How far back from the arrowhead the label's centre stands, along the line.
    const clear = ARROW_ROOM + textWidth(label, SIZE.edgeLabel) / 2 + LABEL_PAD;
    const back = Math.min(across > 0 ? (clear * length) / across : clear, length / 2);
    const at = { x: t.x + ((s.x - t.x) / length) * back, y: t.y + ((s.y - t.y) / length) * back };
    e.style({
      "text-margin-x": at.x - (s.x + t.x) / 2,
      "text-margin-y": at.y - (s.y + t.y) / 2,
    });
  });
}
