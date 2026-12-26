// Copyright (c) 2026 Kenneth Stott
// Canary: ba3949b4-d309-416f-bb0a-a3d2ebe979b4
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2281, REQ-2277: the force preset's names. Each line's name is drawn on its own line, clear of
// every node, every other name and every other line, so that all of them can be read. A force layout
// knows nothing of names, and draws a line shorter than its name with the name under its nodes: the
// nodes then stand apart, about their middle, by the least that gives every name a clear place.

import type { CyInstance } from "../graph/cytoscape-types";
import { LABEL_GAP, PAIR_BEND, labelSize, pairNormal, slot } from "./pairs";

type Pt = { x: number; y: number };

/** A node as drawn: its middle and its size. */
export interface NamedNode extends Pt {
  id: string;
  w: number;
  h: number;
}

/** A line, and the name drawn on it (none for a line without one). */
export interface NamedLine {
  id: string;
  source: string;
  target: string;
  label: string;
}

/** How one line is drawn. */
export interface LaidLine {
  /** The line, from one node's side to the other's. */
  path: Pt[];
  /** Where cytoscape anchors its name: the middle of the line. */
  anchor: Pt;
  /** How far its control point stands to its own left; 0 for a line alone between its nodes. */
  bend: number;
  /** A line from a node to itself: its loop's control points stand ``reach`` above the node's middle,
   * ``half`` to each side. */
  loop?: { reach: number; half: number };
}

/** A name placed: its middle, how much of it lies on nodes and other names (model px squared), and
 * the other lines that run under it, by id. */
export interface PlacedName {
  at: Pt;
  covered: number;
  crossed: string[];
}

/** The room kept between a name and a node (an arrowhead stands in it). */
const NODE_ROOM = 8;
/** The least step between the places tried along a line, and the most of them to either side of its
 * middle. */
const ALONG = 6;
const PLACES = 12;
/** The segments a bent line is measured in. */
const SEGMENTS = 16;
/** Half the width of the one loop above a node, at its control points. */
const LOOP_HALF = 24;
/** The step the nodes are spread by until every name has a clear place. */
const SPREAD = 1.2;
/** How far the nodes are spread to clear a name of the lines under it. Two lines that run along each
 * other keep crossing however far apart their nodes stand; past this a name need only be clear of
 * nodes and names. */
const LINE_SPREAD = 3;
/** Past this no spread helps: two nodes stand at one point. */
const MAX_SPREAD = 1000;

/** Where the ray from ``n``'s middle toward ``to`` leaves its box. */
function side(n: NamedNode, to: Pt): Pt {
  const dx = to.x - n.x;
  const dy = to.y - n.y;
  const f = Math.max(Math.abs(dx) / (n.w / 2), Math.abs(dy) / (n.h / 2));
  return f === 0 ? { x: n.x, y: n.y } : { x: n.x + dx / f, y: n.y + dy / f };
}

const between = (p: Pt, q: Pt, t: number): Pt => ({
  x: p.x + (q.x - p.x) * t,
  y: p.y + (q.y - p.y) * t,
});

/** The curve with one control point (cytoscape's unbundled bezier) from ``p`` to ``q``, at ``t``. */
const curve = (p: Pt, c: Pt, q: Pt, t: number): Pt =>
  between(between(p, c, t), between(c, q, t), t);

/** How wide a loop is at ``up`` of its height, to one side, as a share of its control point's: each
 * side is a curve from the node to the loop's top. */
function loopWidth(up: number): number {
  const u = Math.sqrt(1 - up);
  return 2 * u * (1 - u);
}

/** How each of ``lines`` is drawn between ``nodes``, by id. One alone between its nodes is straight.
 * Those sharing a pair bend apart, evenly about the straight line, far enough that the name on each
 * clears the next one's line. A node's lines to itself loop above it, one over the other. */
export function layLines(
  nodes: ReadonlyMap<string, NamedNode>,
  lines: NamedLine[],
): Map<string, LaidLine> {
  const out = new Map<string, LaidLine>();
  const pairs = new Map<string, NamedLine[]>();
  for (const k of lines) {
    const key = JSON.stringify([k.source, k.target].sort());
    pairs.set(key, [...(pairs.get(key) ?? []), k]);
  }
  for (const own of pairs.values()) {
    const first = nodes.get(own[0].source) as NamedNode;
    const second = nodes.get(own[0].target) as NamedNode;
    if (first === second) {
      const base = first.h / 2 + NODE_ROOM;
      let top = base;
      let widest = 0;
      for (const k of own) {
        const { w, h } = labelSize(k.label);
        const reach = top + h / 2;
        // Wide enough to pass outside the names within it.
        const half =
          widest === 0
            ? LOOP_HALF
            : (widest / 2 + LABEL_GAP) /
              Math.min(loopWidth(base / reach), loopWidth((top - LABEL_GAP) / reach));
        top += h + LABEL_GAP;
        widest = Math.max(widest, w);
        const at = (x: number): Pt => ({ x: first.x + x, y: first.y - reach });
        const arc = (x: number) =>
          Array.from({ length: SEGMENTS + 1 }, (_, j) => curve(first, at(x), at(0), j / SEGMENTS));
        out.set(k.id, {
          path: [...arc(-half), ...arc(half).reverse()],
          anchor: at(0),
          bend: 0,
          loop: { reach, half },
        });
      }
      continue;
    }
    const normal = pairNormal(first, second);
    /** How far a name reaches from its middle, across the pair. */
    const across = (k: NamedLine) => {
      const { w, h } = labelSize(k.label);
      return (Math.abs(normal.x) * w + Math.abs(normal.y) * h) / 2;
    };
    // A curve passes half its bend from the straight line at its middle, and a little less to
    // either side, where the names of a pair stand past each other.
    const apart = Math.max(PAIR_BEND, 2.2 * (Math.max(...own.map(across)) + LABEL_GAP));
    own.forEach((k, i) => {
      const bend = slot(i, own.length) * apart;
      const [s, t] = [nodes.get(k.source) as NamedNode, nodes.get(k.target) as NamedNode];
      const mid = between(side(first, second), side(second, first), 0.5);
      const control = { x: mid.x + normal.x * bend, y: mid.y + normal.y * bend };
      const [p, q] = [side(s, bend === 0 ? t : control), side(t, bend === 0 ? s : control)];
      const path =
        bend === 0
          ? [p, q]
          : Array.from({ length: SEGMENTS + 1 }, (_, j) => curve(p, control, q, j / SEGMENTS));
      out.set(k.id, {
        path,
        anchor: bend === 0 ? between(p, q, 0.5) : curve(p, control, q, 0.5),
        // Cytoscape's distances are to a line's own left, which is the pair's for one drawn its way.
        bend: s === first ? bend : -bend,
      });
    });
  }
  return out;
}

/** Whether the segment from ``p`` to ``q`` meets the box ``w`` by ``h`` about ``c``. */
function meets(p: Pt, q: Pt, c: Pt, w: number, h: number): boolean {
  let from = 0;
  let to = 1;
  for (const [a, d, lo, hi] of [
    [p.x, q.x - p.x, c.x - w / 2, c.x + w / 2],
    [p.y, q.y - p.y, c.y - h / 2, c.y + h / 2],
  ]) {
    if (d === 0) {
      if (a <= lo || a >= hi) return false;
      continue;
    }
    const [t1, t2] = [(lo - a) / d, (hi - a) / d];
    from = Math.max(from, Math.min(t1, t2));
    to = Math.min(to, Math.max(t1, t2));
  }
  return from < to;
}

/** The places along ``path`` a name may stand at, a step apart, nearest the middle first. */
function places(path: Pt[]): Pt[] {
  const lengths = path.slice(1).map((q, i) => Math.hypot(q.x - path[i].x, q.y - path[i].y));
  const total = lengths.reduce((s, l) => s + l, 0);
  const at = (d: number): Pt => {
    let i = 0;
    while (i < lengths.length - 1 && d > lengths[i]) d -= lengths[i++];
    return lengths[i] === 0 ? path[i] : between(path[i], path[i + 1], d / lengths[i]);
  };
  const out = [at(total / 2)];
  const step = Math.max(ALONG, total / 2 / PLACES);
  for (let d = step; d < total / 2; d += step) out.push(at(total / 2 - d), at(total / 2 + d));
  return out;
}

/** Where the name of each of ``lines``, drawn as ``laid``, stands on its line, by id: the place
 * nearest the line's middle that is clear of every node, every name placed before it and every other
 * line; with none, the one that covers least of them. The shortest lines, with the least choice, are
 * placed first. A loop's name stands on the loop's top. */
export function placeNames(
  nodes: ReadonlyMap<string, NamedNode>,
  lines: NamedLine[],
  laid: ReadonlyMap<string, LaidLine>,
): Map<string, PlacedName> {
  const out = new Map<string, PlacedName>();
  const drawn = lines.map((k) => {
    const line = laid.get(k.id) as LaidLine;
    const xs = line.path.map((p) => p.x);
    const ys = line.path.map((p) => p.y);
    const [x1, x2] = [Math.min(...xs), Math.max(...xs)];
    const [y1, y2] = [Math.min(...ys), Math.max(...ys)];
    return { k, ...line, x1, x2, y1, y2 };
  });
  const length = (path: Pt[]) =>
    path.slice(1).reduce((s, q, i) => s + Math.hypot(q.x - path[i].x, q.y - path[i].y), 0);
  const named = drawn
    .filter((d) => d.k.label !== "")
    .map((d) => ({ ...d, rank: d.loop === undefined ? length(d.path) : -1 }))
    .sort((p, q) => p.rank - q.rank || (p.k.id < q.k.id ? -1 : 1));
  const boxes = [...nodes.values()].map((n) => ({
    x: n.x,
    y: n.y,
    w: n.w + 2 * NODE_ROOM,
    h: n.h + 2 * NODE_ROOM,
  }));
  for (const d of named) {
    const { w, h } = labelSize(d.k.label);
    const coveredAt = (at: Pt): number => {
      let covered = 0;
      for (const b of boxes) {
        const x = (w + b.w) / 2 - Math.abs(at.x - b.x);
        const y = (h + b.h) / 2 - Math.abs(at.y - b.y);
        if (x > 1e-6 && y > 1e-6) covered += Math.min(x, w, b.w) * Math.min(y, h, b.h);
      }
      return covered;
    };
    const crossedAt = (at: Pt): string[] =>
      drawn
        .filter(
          (o) =>
            o.k !== d.k &&
            o.x1 < at.x + w / 2 &&
            o.x2 > at.x - w / 2 &&
            o.y1 < at.y + h / 2 &&
            o.y2 > at.y - h / 2 &&
            o.path.slice(1).some((q, i) => meets(o.path[i], q, at, w, h)),
        )
        .map((o) => o.k.id);
    let best: PlacedName | undefined;
    for (const at of d.loop === undefined ? places(d.path) : [d.anchor]) {
      const covered = coveredAt(at);
      if (best !== undefined && covered > best.covered) continue;
      const crossed = crossedAt(at);
      if (best === undefined || covered < best.covered || crossed.length < best.crossed.length)
        best = { at, covered, crossed };
      if (best.covered === 0 && best.crossed.length === 0) break;
    }
    const place = best as PlacedName;
    out.set(d.k.id, place);
    boxes.push({ ...place.at, w: w + 2 * LABEL_GAP, h: h + 2 * LABEL_GAP });
  }
  return out;
}

/** ``nodes`` stood apart, about the middle of them all, by the least step that gives the name of each
 * of ``lines`` a clear place. */
export function spreadForNames(
  nodes: ReadonlyMap<string, NamedNode>,
  lines: NamedLine[],
): Map<string, NamedNode> {
  const all = [...nodes.values()];
  const mean = (of: (n: NamedNode) => number) => all.reduce((s, n) => s + of(n), 0) / all.length;
  const c = { x: mean((n) => n.x), y: mean((n) => n.y) };
  let readable: Map<string, NamedNode> | null = null;
  for (let f = 1; f < MAX_SPREAD; f *= SPREAD) {
    if (f > LINE_SPREAD && readable !== null) return readable;
    const apart = new Map(
      all.map((n) => [n.id, { ...n, x: c.x + (n.x - c.x) * f, y: c.y + (n.y - c.y) * f }]),
    );
    const names = [...placeNames(apart, lines, layLines(apart, lines)).values()];
    if (names.some((n) => n.covered > 0)) continue;
    if (names.every((n) => n.crossed.length === 0)) return apart;
    readable ??= apart;
  }
  throw new Error("spreadForNames: two nodes stand at one point");
}

/** The order each of ``names``' lines is drawn in, by id: over the lines that run under its name, so
 * that none is drawn across it. Of two that run under each other's, one is drawn first. */
export function drawOrder(names: ReadonlyMap<string, PlacedName>): Map<string, number> {
  const out = new Map<string, number>();
  const above = (id: string): number => {
    const known = out.get(id);
    if (known !== undefined) return known;
    out.set(id, 0); // while the lines under it are ordered: one that comes back to it goes over it
    const order = Math.max(-1, ...(names.get(id)?.crossed ?? []).map(above)) + 1;
    out.set(id, order);
    return order;
  };
  for (const id of names.keys()) above(id);
  return out;
}

/** How long the force layout should draw a line named ``label``, side to side: its name's width, the
 * room for its ends, and no less than cytoscape's own 50. */
export const lineLength = (label: string): number =>
  label === "" ? 50 : Math.max(50, labelSize(label).w + 2 * NODE_ROOM);

/** Draws every line of ``cy`` and its name (layLines, placeNames). ``spread`` first stands the nodes
 * apart to give every name a clear place (spreadForNames); without it they stay where the reader put
 * them. */
export function drawNames(cy: CyInstance, spread: boolean): void {
  let nodes = new Map<string, NamedNode>();
  cy.nodes().forEach((n) => {
    nodes.set(n.id(), { id: n.id(), ...n.position(), w: n.width(), h: n.height() });
  });
  const lines: NamedLine[] = [];
  cy.edges().forEach((e) => {
    lines.push({
      id: e.id(),
      source: String(e.data("source")),
      target: String(e.data("target")),
      label: String(e.data("label") ?? ""), // a line drawn without a name has none
    });
  });
  if (spread && nodes.size > 0) {
    nodes = spreadForNames(nodes, lines);
    nodes.forEach((n) => cy.getElementById(n.id).position({ x: n.x, y: n.y }));
  }
  const laid = layLines(nodes, lines);
  const names = placeNames(nodes, lines, laid);
  const order = drawOrder(names);
  laid.forEach((line, id) => {
    const name = names.get(id);
    cy.getElementById(id).style({
      ...(line.loop === undefined
        ? line.bend === 0
          ? { "curve-style": "straight" }
          : {
              "curve-style": "unbundled-bezier",
              "control-point-distances": line.bend,
              "control-point-weights": 0.5,
            }
        : {
            "curve-style": "bezier",
            "loop-direction": "0deg",
            "loop-sweep": `${-2 * Math.atan2(line.loop.half, line.loop.reach)}rad`,
            // Cytoscape stands a loop's control points 1.4 times this distance out.
            "control-point-step-size": Math.hypot(line.loop.reach, line.loop.half) / 1.4,
          }),
      "text-margin-x": name ? name.at.x - line.anchor.x : 0,
      "text-margin-y": name ? name.at.y - line.anchor.y : 0,
      "z-index": order.get(id) ?? 0, // a line without a name is under them all
    });
  });
}
