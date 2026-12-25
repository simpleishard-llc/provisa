// Copyright (c) 2026 Kenneth Stott
// Canary: 8e3f1a6b-5c27-4d90-b4e8-1f7a9c2d5e30
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2174, REQ-2239 (amended 2026-11-11, TERMS SIT LEVEL WITH THEIR COLUMNS; THE SCORE IS THE ANGLE
// OF THE LINES; EACH SIBLING TERM ON ITS OWN ROW; amended 2026-11-12, COLUMNS ARE FIXED; TABLES,
// PRODUCTS AND TERMS ALIGN TO THEM): the lanes preset. Every lane but the last (the ``beside`` lane,
// the terms) is sorted left to right, one lane at a time, by a sort and not a search (sortLanes): the
// first lane keeps the order it is given; each lane after it is sorted by the places of what its nodes
// join in the lanes to their left (the mean when a node joins several; those lanes spread evenly over
// the tallest lane's height for the sort), nodes tied on that key next to those reaching the same
// nodes two lanes on (tables sharing terms), then in the order given. The lane just left of the beside
// lane (the columns) is then fixed: packed, in its sorted order, from the top (alignedRows). Every
// other lane is aligned to it: a node at the midpoint of the top and bottom nodes it reaches there
// through the lanes between (a table its columns, a folded table its more-columns node, a product its
// tables' columns); nodes of one lane whose midpoints fall closer than the node gap keep their order
// and move apart by the least; a node reaching nothing sits a node gap below the one before it. The
// beside lane is placed, not sorted (placeRows), scored by how far its lines to the lane on its left
// are from horizontal: a node joining one node there sits level with it, one joining several level
// with the one leaving its lines flattest in total (fewer crossings, then the higher, on a tie), the
// children of one parent (and a parent joining nothing on its left, with them) a block on adjacent
// rows placed where its lines are flattest in total; a block never takes a row another has taken.
// Each node has its own row. The lines between two nodes of the beside lane run beside it, on its
// right, never through its rows (besideRoutes). Each lane is boxed round its own nodes and those
// lines, titled as a group is, the boxes a gap apart.

import type { CyInstance, CyLayoutOptions } from "../graph/cytoscape-types";
import type { CyCanvas } from "./cyCanvas";
import type { Core, ElementDefinition } from "./core";
import { edgeElement, textWidth, type GraphEdgeSpec } from "./model";
import { SIZE, groupHue } from "./tokens";
import type { At } from "./tipPlacement";
import { bendPair, linePairs } from "./pairs";
import { segmentCoords } from "./taxi";
import { fitClear } from "./viewport";

export interface LanesOptions {
  /** The lanes, left to right. */
  lanes: { id: string; title: string }[];
  /** The lane whose own lines (between two of its nodes) run beside it, on its right. */
  beside?: string;
  /** The parts a lane's nodes stand in, top to bottom, each titled over its first node; a node names
   * its own (GraphNodeSpec.section). A lane none of whose nodes names one is not in parts. */
  sections?: { id: string; title: string }[];
  /** A glance (a card): the lanes sit closer. */
  tight?: boolean;
}

/** The space between two lanes' boxes; a glance's lanes sit closer. */
export const LANE_GAP = 44;
const TIGHT_LANE_GAP = 16;
/** A lane's box round its nodes, and the room above them for its title. */
export const LANE_PAD = 16;
/** A lane box's dashed border, as drawn past its size (stylesheet). */
const LANE_EDGE = 2;
const LANE_TITLE = 12;
/** The least gap between two nodes of a lane. */
export const NODE_GAP = 8;
/** The height of a section's title, and the room it keeps from the section above it. */
const SECTION_TITLE = 14;
const SECTION_GAP = 10;
/** How far right of its lane's widest node the first line beside the lane runs, and the step out
 * to each next one. */
const TRACK_INSET = 14;
const TRACK_STEP = 12;
/** The space between a line's name and the first track, and between two names on one run. */
const NAME_GAP = 4;
/** The room a name leaves at its node's side, for an arrowhead. */
const NAME_END = 8;
/** A line's name: its text background's padding (stylesheet) and its line height. */
const NAME_PAD = 2;
const NAME_LINE = 1.25;
const NAME_HEIGHT = SIZE.edgeLabel * NAME_LINE + 2 * NAME_PAD;
/** How far inside its node's top and bottom a run leaves it (sidePorts): a name on it reaches less
 * than half the node gap past the node. */
const PORT_INSET = NODE_GAP / 2;
/** The least drop between two of a node's runs: a run clears the name on the next one. */
const PORT_STEP = 8;

/** A node as placeLanes reads it: its size, and the place of its section among its lane's. */
export interface LaneItem {
  id: string;
  w: number;
  h: number;
  section?: number;
}

/** A lane: its nodes, and the width its sections' titles need. */
export interface LaneOf {
  id: string;
  items: LaneItem[];
  minWidth?: number;
}

const sectionOf = (n: LaneItem) => n.section ?? 0;
/** How wide a lane is: its widest node, or its widest section title. */
const laneWidth = (l: LaneOf) => Math.max(l.minWidth ?? 0, ...l.items.map((n) => n.w));
/** The gap between two nodes of a lane, one under the other: a section's title stands in it where the
 * lower one starts a section. */
const gapBetween = (above: LaneItem, below: LaneItem) =>
  sectionOf(above) === sectionOf(below) ? NODE_GAP : SECTION_GAP + SECTION_TITLE + NODE_GAP / 2;

/** A line between two nodes, and its name (drawn beside it when it runs beside its lane). */
export interface LaneLine {
  id: string;
  source: string;
  target: string;
  label?: string;
  /** Laid over the placed lane, placing nothing. */
  overlay?: boolean;
}

/** Two keys equal within the float tolerance: a relative 1e-14 (a node with no key, Infinity, equals
 * only another with none). */
const same = (p: number, q: number) =>
  p === q ||
  (Number.isFinite(p) &&
    Number.isFinite(q) &&
    Math.abs(p - q) <= 1e-14 * Math.max(Math.abs(p), Math.abs(q)));

/** ``lanes`` (left to right) each in its drawn order. The first keeps its order, and so does the
 * ``beside`` lane (placeRows places it). Each other lane is sorted, once, by the places (each lane but
 * the beside lane spread evenly, spreadRows) of what its nodes join in the lanes to their left: a
 * node by the mean height of those; a node joining nothing to its left by the nodes of its own lane it
 * joins that are sorted (the mean of theirs), and one joining neither after the rest. Nodes tied on that key (the tables of one
 * product) stand next to those reaching the most of the same nodes two or more lanes on (the terms
 * their columns bind): each after the first is the one sharing most with the one before it, ties and
 * none shared in the order given. Placing a lane moves no lane to its left, so each lane is sorted on
 * its left neighbours' final places. A lane in sections is sorted within each, the sections in their
 * order (REQ-2459, amended 2026-12-24). */
export function sortLanes(
  lanes: LaneOf[],
  lines: LaneLine[],
  beside?: string,
  gap: number = LANE_GAP,
  overlay: ReadonlySet<string> = new Set(),
): LaneOf[] {
  const laneOf = new Map<string, number>();
  lanes.forEach((l, i) => l.items.forEach((n) => laneOf.set(n.id, i)));
  const near = new Map<string, string[]>();
  const join = (a: string, b: string) => near.set(a, [...(near.get(a) ?? []), b]);
  for (const k of lines) {
    if (!laneOf.has(k.source) || !laneOf.has(k.target)) continue;
    join(k.source, k.target);
    join(k.target, k.source);
  }
  /** The nodes two or more lanes right of ``id`` reached by stepping right. */
  const reach = (id: string): Set<string> => {
    const from = laneOf.get(id) as number;
    const out = new Set<string>();
    const seen = new Set([id]);
    const todo = [id];
    while (todo.length > 0) {
      const at = todo.pop() as string;
      for (const m of near.get(at) ?? []) {
        if (seen.has(m) || (laneOf.get(m) as number) <= (laneOf.get(at) as number)) continue;
        seen.add(m);
        todo.push(m);
        if ((laneOf.get(m) as number) >= from + 2) out.add(m);
      }
    }
    return out;
  };
  const out = lanes.map((l) => ({ ...l, items: [...l.items] }));
  for (let i = 1; i < out.length; i++) {
    if (out[i].id === beside) continue;
    const at = placeAcross(out, lines, beside, gap, overlay, spreadRows(out, beside));
    const y = (id: string) => (at.get(id) as At).y;
    const mean = (ys: number[]) => ys.reduce((s, v) => s + v, 0) / ys.length;
    const key = new Map<string, number>();
    for (const n of out[i].items) {
      const ys = (near.get(n.id) ?? []).filter((m) => (laneOf.get(m) as number) < i).map(y);
      if (ys.length > 0) key.set(n.id, mean(ys));
    }
    // A node joining nothing to its left takes its place from the nodes of its lane it joins, nearest
    // the keyed ones first, in the order given.
    for (let grew = true; grew;) {
      grew = false;
      for (const n of out[i].items) {
        if (key.has(n.id)) continue;
        const ks = (near.get(n.id) ?? [])
          .filter((m) => laneOf.get(m) === i && key.has(m))
          .map((m) => key.get(m) as number);
        if (ks.length === 0) continue;
        key.set(n.id, mean(ks));
        grew = true;
      }
    }
    const sorted = out[i].items
      .map((n, order) => ({ n, k: key.get(n.id) ?? Infinity, order }))
      .sort(
        (p, q) =>
          sectionOf(p.n) - sectionOf(q.n) || (same(p.k, q.k) ? 0 : p.k - q.k) || p.order - q.order,
      );
    const items: LaneItem[] = [];
    for (let a = 0; a < sorted.length;) {
      let b = a + 1;
      while (
        b < sorted.length &&
        same(sorted[b].k, sorted[a].k) &&
        sectionOf(sorted[b].n) === sectionOf(sorted[a].n)
      )
        b++;
      items.push(
        ...chainShared(
          sorted.slice(a, b).map((x) => x.n),
          reach,
        ),
      );
      a = b;
    }
    out[i].items = items;
  }
  return out;
}

/** ``tied`` (in the order given) with each after the first the one sharing most of ``reach`` with
 * the one before it; ties, and none shared, in the order given. */
function chainShared(tied: LaneItem[], reach: (id: string) => Set<string>): LaneItem[] {
  if (tied.length < 3) return tied;
  const reached = new Map(tied.map((n) => [n.id, reach(n.id)]));
  const shared = (a: string, b: string) => {
    const rb = reached.get(b) as Set<string>;
    let n = 0;
    for (const x of reached.get(a) as Set<string>) if (rb.has(x)) n++;
    return n;
  };
  const left = [...tied];
  const out = [left.shift() as LaneItem];
  while (left.length > 0) {
    const last = out[out.length - 1].id;
    let pick = 0;
    for (let j = 1; j < left.length; j++)
      if (shared(last, left[j].id) > shared(last, left[pick].id)) pick = j;
    out.push(left.splice(pick, 1)[0]);
  }
  return out;
}

/** The lines between two nodes of ``lane`` (``laneOf``) given its order: each on a track beside the
 * lane, the first track nearest it. A line takes the first track where it meets no line it shares no
 * node with along its span (lines from one node share a track, a comb; two lines between one pair
 * stand on two), the shortest lines first, so a
 * line nests inside a longer one and two lines cross only where their spans interleave. */
function besideTracks(order: string[], lines: LaneLine[]): Map<string, number> {
  const row = new Map(order.map((id, i) => [id, i]));
  const spans = lines
    .filter((k) => row.has(k.source) && row.has(k.target) && k.source !== k.target)
    .map((k) => {
      const a = row.get(k.source) as number;
      const b = row.get(k.target) as number;
      return { k, lo: Math.min(a, b), hi: Math.max(a, b) };
    })
    .sort((p, q) => p.hi - p.lo - (q.hi - q.lo) || p.lo - q.lo || (p.k.id < q.k.id ? -1 : 1));
  const tracks: (typeof spans)[] = [];
  const out = new Map<string, number>();
  const joins = (p: LaneLine, id: string) => p.source === id || p.target === id;
  // Two lines laid over the lane share a track only from one source or into one target: end to end
  // on one track they would read as one line past the node between them.
  const shares = (p: LaneLine, q: LaneLine) =>
    p.overlay && q.overlay
      ? (p.source === q.source) !== (p.target === q.target)
      : joins(p, q.source) !== joins(p, q.target);
  for (const s of spans) {
    let t = 0;
    while (
      t < tracks.length &&
      tracks[t].some((o) => o.lo <= s.hi && s.lo <= o.hi && !shares(o.k, s.k))
    )
      t++;
    if (t === tracks.length) tracks.push([]);
    tracks[t].push(s);
    out.set(s.k.id, t);
  }
  return out;
}

/** Where each node of ``lanes`` (left to right, each in its order top to bottom) is drawn. Each node
 * has its own row; each lane is as wide as its widest node, its nodes centred in it, and as wide again
 * as the tracks of the lines beside it (the ``beside`` lane, its ``lines`` inside it); the lanes' boxes
 * stand ``gap`` apart. The heights are alignedRows' (the fixed lane packed, the others aligned to it);
 * the beside lane's rows are placed by placeRows on the places of the lanes to its left; its
 * ``overlay`` lines place nothing. */
export function placeLanes(
  lanes: LaneOf[],
  lines: LaneLine[] = [],
  beside?: string,
  gap: number = LANE_GAP,
  overlay: ReadonlySet<string> = new Set(),
): Map<string, At> {
  return placeAcross(lanes, lines, beside, gap, overlay, alignedRows(lanes, lines, beside));
}

/** The lanes placed as placeLanes places them, with ``rows`` the height of each node of every lane
 * but the beside lane. */
function placeAcross(
  lanes: LaneOf[],
  lines: LaneLine[],
  beside: string | undefined,
  gap: number,
  overlay: ReadonlySet<string>,
  rows: Map<string, number>,
): Map<string, At> {
  const out = new Map<string, At>();
  const drawn = lanes.filter((l) => l.items.length > 0);
  let left = 0;
  for (const [i, { id, items }] of drawn.entries()) {
    const width = laneWidth(drawn[i]);
    const ys = id === beside ? placeRows(items, lines, overlay, (m) => out.get(m)?.y) : rows;
    for (const n of items) out.set(n.id, { x: left + width / 2, y: ys.get(n.id) as number });
    let room = 0;
    if (id === beside) {
      const placed = items.map((n) => ({ ...n, ...(out.get(n.id) as At) }));
      const routes = routesBeside(placed, lines);
      const right = left + width;
      for (const path of routes.values()) room = Math.max(room, path[1].x - right);
      for (const b of besideNames(routes, lines).values()) room = Math.max(room, b.x2 - right);
    }
    const boxes = 2 * (LANE_PAD + LANE_EDGE);
    const named = drawn[i + 1] ? crossingRoom(items, width, drawn[i + 1], lines) : 0;
    left += width + room + boxes + Math.max(gap, named - room - boxes);
  }
  return out;
}

/** REQ-2239: the room the names of the lines between two neighbouring lanes need between the
 * lanes' widest nodes. A line's name is centred on it, so its two nodes stand its name's width
 * apart, with an arrowhead's room and their lane boxes' padding at each end, the name clear of both
 * boxes; a node narrower than its lane's widest sits short of the lane's edge, which moves the name
 * toward the narrower side by half the difference. */
function crossingRoom(here: LaneItem[], width: number, next: LaneOf, lines: LaneLine[]): number {
  const nextWidth = laneWidth(next);
  const inHere = new Map(here.map((n) => [n.id, n]));
  const inNext = new Map(next.items.map((n) => [n.id, n]));
  let need = 0;
  for (const k of lines) {
    if (!k.label) continue;
    const [a, b] = inHere.has(k.source) ? [k.source, k.target] : [k.target, k.source];
    const s = inHere.get(a);
    const t = inNext.get(b);
    if (!s || !t) continue;
    const short = Math.abs((width - s.w) / 2 - (nextWidth - t.w) / 2);
    need = Math.max(need, nameWidth(k.label) + 2 * (NAME_END + LANE_PAD + LANE_EDGE) + short);
  }
  return need;
}

/** The heights sortLanes keys on: every lane but the ``beside`` lane spread over the height of the
 * tallest of them packed, its first node at the top, its last at the bottom, the space between
 * shared evenly (a lone node at the middle). The sort reads a lane's order from these, so a lane's
 * key does not wait on the lanes it orders. */
function spreadRows(lanes: LaneOf[], beside: string | undefined): Map<string, number> {
  const packed = (items: LaneItem[]) =>
    items.reduce((sum, n) => sum + n.h, 0) + NODE_GAP * Math.max(0, items.length - 1);
  const height = Math.max(0, ...lanes.filter((l) => l.id !== beside).map((l) => packed(l.items)));
  const out = new Map<string, number>();
  for (const { id, items } of lanes) {
    if (id === beside || items.length === 0) continue;
    const free = height - items.reduce((sum, n) => sum + n.h, 0);
    const step = items.length > 1 ? free / (items.length - 1) : 0;
    let top = items.length > 1 ? 0 : (height - items[0].h) / 2;
    for (const n of items) {
      out.set(n.id, top + n.h / 2);
      top += n.h + step;
    }
  }
  return out;
}

/** The height of each node of every lane but the ``beside`` lane (REQ-2239, amended 2026-11-12,
 * COLUMNS ARE FIXED; TABLES, PRODUCTS AND TERMS ALIGN TO THEM). The fixed lane, the one just left of
 * the beside lane (the last lane when there is none), is packed in its order from the top, a node gap
 * between rows. Every other lane is aligned to it: a node wants the midpoint of the top and bottom
 * nodes it reaches in the fixed lane along ``lines``, each step a lane nearer the fixed lane (a table
 * its columns, or its one more-columns node; a product its tables' columns). A lane keeps its order;
 * where two wanted places fall closer than the node gap, the nodes move apart by the least (the
 * summed square of the moves). A node reaching nothing in the fixed lane wants nothing: it keeps its
 * place in the order, a node gap below the node before it (above the node after it when none is
 * before it); a lane where no node reaches the fixed lane is packed from the top. */
function alignedRows(
  lanes: LaneOf[],
  lines: LaneLine[],
  beside: string | undefined,
): Map<string, number> {
  const out = new Map<string, number>();
  const at = lanes.findIndex((l) => l.id === beside);
  const fixed = at >= 0 ? at - 1 : lanes.length - 1;
  if (fixed >= 0) stack(lanes[fixed].items, new Map(), out);
  const laneOf = new Map<string, number>();
  lanes.forEach((l, i) => l.items.forEach((n) => laneOf.set(n.id, i)));
  const near = new Map<string, string[]>();
  const join = (a: string, b: string) => near.set(a, [...(near.get(a) ?? []), b]);
  for (const k of lines) {
    if (!laneOf.has(k.source) || !laneOf.has(k.target)) continue;
    join(k.source, k.target);
    join(k.target, k.source);
  }
  /** The heights of the fixed lane's nodes ``id`` reaches, each step a lane nearer it. */
  const reached = (id: string): number[] => {
    const toward = (a: number, b: number) =>
      Math.sign(b - a) === Math.sign(fixed - a) && Math.abs(fixed - b) < Math.abs(fixed - a);
    const ys: number[] = [];
    const seen = new Set([id]);
    const todo = [id];
    while (todo.length > 0) {
      const from = todo.pop() as string;
      for (const m of near.get(from) ?? []) {
        if (seen.has(m) || !toward(laneOf.get(from) as number, laneOf.get(m) as number)) continue;
        seen.add(m);
        if (laneOf.get(m) === fixed) ys.push(out.get(m) as number);
        else todo.push(m);
      }
    }
    return ys;
  };
  lanes.forEach(({ id, items }, i) => {
    if (i === fixed || id === beside) return;
    const want = new Map<string, number>();
    for (const n of items) {
      const ys = reached(n.id);
      if (ys.length > 0) want.set(n.id, (Math.min(...ys) + Math.max(...ys)) / 2);
    }
    stack(items, want, out);
  });
  return out;
}

/** ``items`` (one lane, in order) each at the height it ``want``s, moved apart by the least (the
 * summed square of the moves) so that each two keep their order a node gap apart; one wanting no
 * place sits a node gap below the one before it (above the one after it when none is before it), and
 * a lane wanting none is packed from the top. Into ``out``. */
function stack(items: LaneItem[], want: Map<string, number>, out: Map<string, number>): void {
  if (items.length === 0) return;
  // The packed offset of each node from the first: the least distance the order allows.
  const off: number[] = [0];
  for (let i = 1; i < items.length; i++)
    off.push(off[i - 1] + items[i - 1].h / 2 + gapBetween(items[i - 1], items[i]) + items[i].h / 2);
  const wanting = items.flatMap((n, i) => (want.has(n.id) ? [i] : []));
  const y: (number | undefined)[] = items.map(() => undefined);
  if (wanting.length === 0) items.forEach((_, i) => (y[i] = items[0].h / 2 + off[i]));
  else {
    // Less its offset, each wanted place must not fall: pool adjacent violators to their mean.
    const pools: { sum: number; n: number; from: number }[] = [];
    for (const [k, i] of wanting.entries()) {
      pools.push({ sum: (want.get(items[i].id) as number) - off[i], n: 1, from: k });
      while (pools.length > 1) {
        const q = pools[pools.length - 1];
        const p = pools[pools.length - 2];
        if (p.sum / p.n <= q.sum / q.n) break;
        p.sum += q.sum;
        p.n += q.n;
        pools.pop();
      }
    }
    pools.forEach((p, j) => {
      const to = j + 1 < pools.length ? pools[j + 1].from : wanting.length;
      for (let k = p.from; k < to; k++) y[wanting[k]] = p.sum / p.n + off[wanting[k]];
    });
    const first = wanting[0];
    for (let i = first - 1; i >= 0; i--) y[i] = (y[first] as number) - (off[first] - off[i]);
    for (let i = first + 1; i < items.length; i++)
      if (y[i] === undefined) y[i] = (y[i - 1] as number) + (off[i] - off[i - 1]);
  }
  items.forEach((n, i) => out.set(n.id, y[i] as number));
}

/** ``x <= y`` within the float tolerance. */
const atMost = (x: number, y: number) => x <= y || same(x, y);

/** The centre height of each of ``items`` (one lane), each on its own row, a node gap between rows.
 * ``yOf`` gives the place of a node already drawn to the left, which is what a node's lines out of
 * the lane run to. A line's score is how far it is from horizontal: its vertical run (the lanes stand
 * a fixed distance apart). The lane's own lines (``lines`` with both ends in it, ``overlay`` aside)
 * run from a parent to its children: the children of one parent, and a parent with no line out of
 * the lane with its children, move as one block, its rows adjacent in the order of their lines' ends
 * (a parent above its children), ties in the order given. Each unit (a node alone or a block) is
 * placed once, where its lines' summed run is least among the places no unit placed before it has
 * taken; ties to the fewer crossings with the lines already placed, then a place level with one of its
 * lines, then the higher. The units go one at a time: nodes with one line out first (level with its
 * end), then those with several, then blocks, then those with none, which sit nearest the nodes of the
 * lane they join (below the rest when they join none); within each, from the top, then in the order
 * given. */
export function placeRows(
  items: LaneItem[],
  lines: LaneLine[],
  overlay: ReadonlySet<string>,
  yOf: (id: string) => number | undefined,
): Map<string, number> {
  const index = new Map(items.map((n, i) => [n.id, i]));
  const size = new Map(items.map((n) => [n.id, n.h]));
  const wants = new Map<string, number[]>(items.map((n) => [n.id, []]));
  const children = new Map<string, string[]>();
  const kin = new Map<string, string[]>(items.map((n) => [n.id, []]));
  const seen = new Set<string>();
  for (const k of lines) {
    const s = index.has(k.source);
    const g = index.has(k.target);
    if (s && g) {
      if (k.source === k.target) continue;
      (kin.get(k.source) as string[]).push(k.target);
      (kin.get(k.target) as string[]).push(k.source);
      const pair = `${k.source}>${k.target}`;
      if (overlay.has(k.id) || seen.has(pair)) continue;
      seen.add(pair);
      children.set(k.source, [...(children.get(k.source) ?? []), k.target]);
    } else if (s || g) {
      const y = yOf(s ? k.target : k.source);
      if (y !== undefined) (wants.get(s ? k.source : k.target) as number[]).push(y);
    }
  }
  const root = new Map(items.map((n) => [n.id, n.id]));
  const find = (id: string): string => {
    const r = root.get(id) as string;
    return r === id ? id : find(r);
  };
  const union = (a: string, b: string) => {
    const [p, q] = [find(a), find(b)];
    if (p !== q) root.set(q, p);
  };
  for (const [p, kids] of children) {
    if (kids.length > 1) for (const k of kids) union(kids[0], k);
    if ((wants.get(p) as number[]).length === 0) for (const k of kids) union(p, k);
  }

  /** The height that leaves ``ys`` flattest in total: their median (the upper of the two middle). */
  const flattest = (ys: number[]) => [...ys].sort((p, q) => p - q)[Math.floor((ys.length - 1) / 2)];
  // A member's place in its block: by its lines' ends; one with none by its children's, above them.
  const depth = new Map<string, number>();
  const keyOf = new Map<string, number>();
  const key = (id: string, path: Set<string> = new Set()): number => {
    const known = keyOf.get(id);
    if (known !== undefined) return known;
    const ys = wants.get(id) as number[];
    let k = Infinity;
    if (ys.length > 0) k = flattest(ys);
    else if (!path.has(id))
      for (const c of children.get(id) ?? [])
        if (find(c) === find(id)) k = Math.min(k, key(c, new Set([...path, id])));
    keyOf.set(id, k);
    return k;
  };
  const depthOf = (id: string, path: Set<string> = new Set()): number => {
    const known = depth.get(id);
    if (known !== undefined) return known;
    let d = 0;
    for (const [p, kids] of children)
      if (kids.includes(id) && find(p) === find(id) && !path.has(p))
        d = Math.max(d, depthOf(p, new Set([...path, id])) + 1);
    depth.set(id, d);
    return d;
  };
  const groups = new Map<string, string[]>();
  for (const n of items) groups.set(find(n.id), [...(groups.get(find(n.id)) ?? []), n.id]);
  const units = [...groups.values()].map((ids) => {
    const members = [...ids].sort(
      (p, q) =>
        (same(key(p), key(q)) ? 0 : key(p) - key(q)) ||
        depthOf(p) - depthOf(q) ||
        (index.get(p) as number) - (index.get(q) as number),
    );
    const off: number[] = [];
    let h = 0;
    for (const id of members) {
      off.push(h + (size.get(id) as number) / 2);
      h += (size.get(id) as number) + NODE_GAP;
    }
    const lineCount = members.reduce((s, id) => s + (wants.get(id) as number[]).length, 0);
    const kind =
      members.length > 1 ? (lineCount > 0 ? 2 : 3) : lineCount === 1 ? 0 : lineCount > 1 ? 1 : 3;
    return { members, off, h: h - NODE_GAP, kind, first: index.get(members[0]) as number };
  });
  const ideal = (u: (typeof units)[number]) =>
    u.kind === 3
      ? Infinity
      : key(u.members.find((id) => (wants.get(id) as number[]).length > 0) as string);
  units.sort(
    (p, q) =>
      p.kind - q.kind || (same(ideal(p), ideal(q)) ? 0 : ideal(p) - ideal(q)) || p.first - q.first,
  );

  const out = new Map<string, number>();
  const taken: [number, number][] = [];
  const fits = (top: number, h: number) =>
    taken.every(([a, b]) => atMost(top + h + NODE_GAP, a) || atMost(b + NODE_GAP, top));
  /** Pairs of lines out of the lane crossing, ``u``'s at ``top`` against those placed. */
  const crossings = (u: (typeof units)[number], top: number) => {
    let n = 0;
    u.members.forEach((id, i) => {
      const y = top + u.off[i];
      for (const c of wants.get(id) as number[])
        for (const [o, oy] of out)
          for (const oc of wants.get(o) as number[])
            if (!same(c, oc) && !same(y, oy) && (c - oc) * (y - oy) < 0) n++;
    });
    return n;
  };
  for (const u of units) {
    const level: number[] = [];
    u.members.forEach((id, i) =>
      (wants.get(id) as number[]).forEach((c) => level.push(c - u.off[i])),
    );
    let score: (top: number) => number;
    if (u.kind === 3) {
      const near = u.members
        .flatMap((id) => kin.get(id) as string[])
        .map((m) => out.get(m))
        .filter((y): y is number => y !== undefined);
      const bottom = Math.max(0, ...taken.map(([, b]) => b + NODE_GAP));
      const aim =
        near.length > 0 ? near.reduce((s, v) => s + v, 0) / near.length - u.h / 2 : bottom;
      level.push(aim);
      score = (top) => Math.abs(top - aim);
    } else
      score = (top) =>
        u.members.reduce(
          (s, id, i) =>
            s + (wants.get(id) as number[]).reduce((t, c) => t + Math.abs(top + u.off[i] - c), 0),
          0,
        );
    const tops = [
      ...level.map((top) => ({ top, level: 0 })),
      ...taken.flatMap(([a, b]) => [
        { top: a - NODE_GAP - u.h, level: 1 },
        { top: b + NODE_GAP, level: 1 },
      ]),
    ]
      .filter((c) => fits(c.top, u.h))
      .map((c) => ({
        ...c,
        score: score(c.top),
        crossings: u.kind === 3 ? 0 : crossings(u, c.top),
      }));
    tops.sort(
      (p, q) =>
        (same(p.score, q.score) ? 0 : p.score - q.score) ||
        p.crossings - q.crossings ||
        p.level - q.level ||
        p.top - q.top,
    );
    const top = tops[0].top;
    u.members.forEach((id, i) => out.set(id, top + u.off[i]));
    taken.push([top, top + u.h]);
  }
  return out;
}

/** The route of each line between two nodes of ``lane`` as drawn on ``cy``: out of its first node's
 * right side to its track beside the lane, down (or up) the track, and into its other node's right
 * side, by id. */
export function besideRoutes(cy: Core, lane: string): Map<string, At[]> {
  return routesBeside(
    placedItems(cy).filter((n) => n.lane === lane),
    drawnLines(cy),
  );
}

/** The lines drawn on ``cy``, with their names. */
function drawnLines(cy: Core): LaneLine[] {
  const lines: LaneLine[] = [];
  cy.edges().forEach((e) => {
    lines.push({
      id: e.id(),
      source: e.data("source") as string,
      target: e.data("target") as string,
      label: (e.data("label") as string | undefined) ?? "",
      overlay: e.data("overlay") === true,
    });
  });
  return lines;
}

/** The routes of those of ``lines`` between two of ``items`` (one lane, placed), as besideRoutes. */
function routesBeside(
  items: (LaneItem & { x: number; y: number })[],
  all: LaneLine[],
): Map<string, At[]> {
  const out = new Map<string, At[]>();
  if (items.length === 0) return out;
  const byId = new Map(items.map((n) => [n.id, n]));
  const lines = all.filter((k) => byId.has(k.source) && byId.has(k.target));
  const order = [...items].sort((p, q) => p.y - q.y).map((n) => n.id);
  const tracks = besideTracks(order, lines);
  const tracked = lines.filter((k) => tracks.has(k.id));
  const right = Math.max(...items.map((n) => n.x + n.w / 2));
  const ports = sidePorts(byId, tracked, tracks);
  /** Where line ``k`` leaves ``n``'s side. */
  const leaves = (n: (typeof items)[number], k: LaneLine): At => ({
    x: n.x + n.w / 2,
    y: n.y + (ports.get(n.id)?.get(k.id) ?? 0), // a node carrying no name has its lines at its middle
  });
  // The first track stands far enough out that each node's names (besideNames) fit on its runs
  // across to the tracks, clear of every line running down them.
  const names = sideNames(tracked, (k, end) => leaves(byId.get(end) as (typeof items)[number], k));
  const inset = Math.max(
    TRACK_INSET,
    ...[...names.values()].map(
      (own) => own[0].at.x + NAME_END + columnsWidth(columnsOf(own)) + NAME_GAP - right,
    ),
  );
  for (const k of tracked) {
    const t = tracks.get(k.id) as number;
    const x = right + inset + t * TRACK_STEP;
    const s = byId.get(k.source) as (typeof items)[number];
    const g = byId.get(k.target) as (typeof items)[number];
    const [a, b] = [leaves(s, k), leaves(g, k)];
    out.set(k.id, [a, { x, y: a.y }, { x, y: b.y }, b]);
  }
  return out;
}

/** A name on one of a node's runs: its line, its width, and where its run leaves the node. */
interface SideName {
  id: string;
  w: number;
  at: At;
}

/** The names of ``lines`` by the node each is drawn at (ownEnds), ``leaves`` where a line leaves it. */
function sideNames(
  lines: LaneLine[],
  leaves: (k: LaneLine, end: string) => At,
): Map<string, SideName[]> {
  const out = new Map<string, SideName[]>();
  const own = ownEnds(lines);
  for (const k of lines) {
    const end = own.get(k.id) as string;
    if (!k.label) continue;
    const name = { id: k.id, w: nameWidth(k.label), at: leaves(k, end) };
    out.set(end, [...(out.get(end) ?? []), name]);
  }
  return out;
}

/** ``names`` (one node's) in the columns they stand in, left first: each, top to bottom, in the first
 * column whose last name is a name's height above it. */
function columnsOf(names: SideName[]): SideName[][] {
  const columns: SideName[][] = [];
  for (const n of [...names].sort((p, q) => p.at.y - q.at.y)) {
    const free = columns.find((c) => n.at.y - c[c.length - 1].at.y >= NAME_HEIGHT);
    if (free) free.push(n);
    else columns.push([n]);
  }
  return columns;
}

/** The width of ``columns`` of names, ``NAME_GAP`` apart. */
const columnsWidth = (columns: SideName[][]): number =>
  columns.reduce((s, c) => s + Math.max(...c.map((n) => n.w)), 0) + (columns.length - 1) * NAME_GAP;

/** The lines of each node that carries a name (ownEnds) as they leave its side: a run for each line
 * named there, and one that its other lines share as a comb. */
function sideRuns(lines: LaneLine[]): Map<string, LaneLine[][]> {
  const own = ownEnds(lines);
  const named = new Map<string, LaneLine[][]>();
  for (const k of lines) {
    const end = own.get(k.id) as string;
    if (k.label) named.set(end, [...(named.get(end) ?? []), [k]]);
  }
  for (const [node, runs] of named) {
    const alone = new Set(runs.map(([k]) => k.id));
    const comb = lines.filter((k) => !alone.has(k.id) && (k.source === node || k.target === node));
    if (comb.length > 0) runs.push(comb);
  }
  return named;
}

/** The height a node needs for its runs (sideRuns) to leave its side ``PORT_STEP`` apart, by id. */
function sideHeights(lines: LaneLine[]): Map<string, number> {
  return new Map(
    [...sideRuns(lines)].map(([id, runs]) => [id, (runs.length - 1) * PORT_STEP + 2 * PORT_INSET]),
  );
}

/** The ports of each of ``nodes`` that carries a name: its runs (sideRuns) leave its side one under
 * another, centred on its middle, so that no line runs behind another's name. Runs up stand above
 * runs down, each nearer the edge the nearer its track, so no two cross. A name's height apart, the
 * names stand in one column; closer than that, in several (columnsOf). A node with one run has it at
 * its middle. By node, how far below its middle each of its lines leaves it, by the line's id. */
function sidePorts(
  nodes: Map<string, LaneItem & { y: number }>,
  lines: LaneLine[],
  tracks: Map<string, number>,
): Map<string, Map<string, number>> {
  const out = new Map<string, Map<string, number>>();
  for (const [id, runs] of sideRuns(lines)) {
    const node = nodes.get(id) as LaneItem & { y: number };
    /** A run's place, top to bottom: under 0 going up, over 0 going down, 0 going both ways. */
    const place = (run: LaneLine[]): number => {
      const near = 1 / (1 + Math.min(...run.map((k) => tracks.get(k.id) as number)));
      const ways = run.map((k) =>
        Math.sign((nodes.get(k.source === id ? k.target : k.source)?.y as number) - node.y),
      );
      return ways.every((w) => w === ways[0]) ? ways[0] * near : 0;
    };
    const order = runs
      .map((run) => ({ run, at: place(run) }))
      .sort((p, q) => p.at - q.at || (p.run[0].id < q.run[0].id ? -1 : 1));
    const step =
      order.length === 1
        ? 0
        : Math.min(NAME_HEIGHT + 1, (node.h - 2 * PORT_INSET) / (order.length - 1));
    const drop = new Map<string, number>();
    order.forEach(({ run }, i) => {
      for (const k of run) drop.set(k.id, (i - (order.length - 1) / 2) * step);
    });
    out.set(id, drop);
  }
  return out;
}

/** A line's name as drawn: as wide as its text, its background's padding round it. */
const nameWidth = (text: string) => textWidth(text, SIZE.edgeLabel) + 2 * NAME_PAD;

/** The end of each of ``lines`` (between nodes of one lane) whose run across to the tracks is its
 * own, by id: the end at the node with fewer of ``lines``, which the line does not share as a comb
 * with the node's other lines; the source when the two have as many. */
function ownEnds(lines: LaneLine[]): Map<string, string> {
  const degree = new Map<string, number>();
  for (const k of lines)
    for (const id of [k.source, k.target]) degree.set(id, (degree.get(id) ?? 0) + 1);
  return new Map(
    lines.map((k) => [
      k.id,
      (degree.get(k.target) as number) < (degree.get(k.source) as number) ? k.target : k.source,
    ]),
  );
}

/** How far above and below its node's middle a loop's control points stand: the loop is half as tall
 * each way, clear of a name and inside its node's row. */
const LOOP_HALF = 24;

/** REQ-2281 (amended 2026-12-23): the loops on the left of the ``beside`` lane when it is the first
 * lane, where nothing else is drawn: each line from a node to itself, by id, its reach out from the
 * node's middle. A node's loops stand one outside the other, by id, each as far out as its name
 * takes beside the ones within it. */
export function sideLoops(items: LaneItem[], lines: LaneLine[]): Map<string, number> {
  const out = new Map<string, number>();
  for (const n of items) {
    let edge = n.w / 2 + NAME_END;
    for (const k of lines
      .filter((l) => l.source === n.id && l.target === n.id)
      .sort((p, q) => (p.id < q.id ? -1 : 1))) {
      const w = k.label ? nameWidth(k.label) : TRACK_STEP;
      out.set(k.id, edge + w / 2);
      edge += w + NAME_GAP;
    }
  }
  return out;
}

/** Draws ``loops`` (sideLoops) to the left of their nodes, each name on its loop's far end. */
function drawSideLoops(cy: Core, loops: Map<string, number>): void {
  loops.forEach((reach, id) => {
    const sweep = 2 * Math.atan2(LOOP_HALF, reach);
    cy.getElementById(id).style({
      "loop-direction": "-90deg",
      "loop-sweep": `${-sweep}rad`,
      // Cytoscape stands a loop's control points 1.4 times this distance out.
      "control-point-step-size": Math.hypot(reach, LOOP_HALF) / 1.4,
    });
  });
}

/** A box drawn on the canvas. */
export interface NameBox {
  x1: number;
  y1: number;
  x2: number;
  y2: number;
}

/** Where the name of each of ``lines`` running beside its lane on ``routes`` (besideRoutes) is
 * drawn, by id: on its own run across from a node to its track (ownEnds), level with that run,
 * between the node's side (``NAME_END`` clear of it, for an arrowhead) and the first track
 * (``NAME_GAP`` short of it), where no line runs down. A node's names stand in columns that keep
 * them clear of each other (``columnsOf``), centred on that span; besideRoutes sets the first track
 * out far enough for them. A line with no name has no box. */
export function besideNames(routes: Map<string, At[]>, lines: LaneLine[]): Map<string, NameBox> {
  const out = new Map<string, NameBox>();
  if (routes.size === 0) return out;
  const tracked = lines.filter((k) => routes.has(k.id));
  const firstTrack = Math.min(...[...routes.values()].map((p) => p[1].x));
  const byNode = sideNames(tracked, (k, end) => {
    const p = routes.get(k.id) as At[];
    return end === k.source ? p[0] : p[3];
  });
  byNode.forEach((names) => {
    const columns = columnsOf(names);
    const from = names[0].at.x + NAME_END;
    const to = firstTrack - NAME_GAP;
    let x1 = (from + to) / 2 - columnsWidth(columns) / 2;
    for (const column of columns) {
      const width = Math.max(...column.map((n) => n.w));
      for (const n of column) {
        const mid = x1 + width / 2;
        out.set(n.id, {
          x1: mid - n.w / 2,
          x2: mid + n.w / 2,
          y1: n.at.y - NAME_HEIGHT / 2,
          y2: n.at.y + NAME_HEIGHT / 2,
        });
      }
      x1 += width + NAME_GAP;
    }
  });
  return out;
}

/** Lays ``cy`` out in lanes; ``done`` once it is placed. */
export function runLanes(
  cy: Core,
  canvas: CyCanvas,
  opts: LanesOptions,
  overlay: GraphEdgeSpec[],
  done: () => void,
): void {
  // Nothing is placed by a layout: the order is a sort, the beside lane's rows are placed by their
  // lines, and the places follow from them. The null
  // layout only gives the canvas its one run, which ends the core cleanly if it goes first.
  canvas.run(cy.layout({ name: "null" } as CyLayoutOptions), () => {
    cy.add(overlay.map((e) => edgeElement(e)) as unknown as ElementDefinition[]);
    const lines = drawnLines(cy);
    if (opts.beside !== undefined) growSides(cy, opts.beside, lines);
    const items = placedItems(cy, opts.sections);
    const gap = opts.tight ? TIGHT_LANE_GAP : LANE_GAP;
    const laid = new Set(overlay.map((e) => e.id));
    const lanes = sortLanes(
      opts.lanes.map((l) => {
        const own = items.filter((n) => n.lane === l.id);
        return { id: l.id, items: own, minWidth: titlesWidth(own, opts.sections) };
      }),
      lines,
      opts.beside,
      gap,
      laid,
    );
    const where = placeLanes(lanes, lines, opts.beside, gap, laid);
    cy.batch(() => where.forEach((p, id) => cy.getElementById(id).position(p)));
    const routed = opts.beside === undefined ? new Set<string>() : routeBeside(cy, opts.beside);
    const loops = loopsBeside(cy, opts);
    drawSideLoops(cy, loops);
    for (const id of loops.keys()) routed.add(id);
    bendLanePairs(cy as unknown as CyInstance, routed);
    boxLanes(cy, opts);
    titleSections(cy, opts);
    fitClear(cy as unknown as CyInstance, 24);
    done();
  });
}

/** Makes each node of ``lane`` tall enough for its lines beside the lane (sideHeights). */
function growSides(cy: Core, lane: string, lines: LaneLine[]): void {
  const inLane = (id: string) => cy.getElementById(id).data("lane") === lane;
  const own = lines.filter((k) => k.source !== k.target && inLane(k.source) && inLane(k.target));
  sideHeights(own).forEach((h, id) => {
    const n = cy.getElementById(id);
    if ((n.data("h") as number) < h) n.data("h", h);
  });
}

/** The side loops of the lanes drawn on ``cy`` (sideLoops): none unless the beside lane is first. */
function loopsBeside(cy: Core, opts: LanesOptions): Map<string, number> {
  if (opts.beside === undefined || opts.lanes[0].id !== opts.beside) return new Map();
  return sideLoops(
    placedItems(cy).filter((n) => n.lane === opts.beside),
    drawnLines(cy),
  );
}

/** REQ-2277, as on every graph (pairs.ts): the lines between one pair of nodes bend apart and
 * their labels are drawn clear of each other. The lines ``routed`` beside their lane each have a
 * track and a name of their own (besideRoutes, besideNames) and are left as they are. */
function bendLanePairs(cy: CyInstance, routed: Set<string>): void {
  for (const [key, lines] of linePairs(cy)) {
    const free = lines.filter((e) => !routed.has(e.id()));
    if (free.length > 1) bendPair(cy, key, free);
  }
}

/** The lines inside ``lane`` drawn on their routes beside it (besideRoutes), as right-angled
 * segments from each node's right side; their ids. */
function routeBeside(cy: Core, lane: string): Set<string> {
  const routes = besideRoutes(cy, lane);
  const names = besideNames(routes, drawnLines(cy));
  routes.forEach((path, id) => {
    const [s, p1, p2, t] = path;
    const c1 = segmentCoords(p1, s, t);
    const c2 = segmentCoords(p2, s, t);
    const e = cy.getElementById(id);
    /** ``p`` on the side of node ``end``, from its middle. */
    const from = (end: string, p: At) => {
      const mid = cy.getElementById(end).position();
      return `${p.x - mid.x}px ${p.y - mid.y}px`;
    };
    e.style({
      "curve-style": "segments",
      "edge-distances": "endpoints",
      "source-endpoint": from(e.data("source") as string, s),
      "target-endpoint": from(e.data("target") as string, t),
      "segment-weights": `${c1.weight} ${c2.weight}`,
      "segment-distances": `${c1.distance} ${c2.distance}`,
    });
    // Its name on its own run across to the track (besideNames): cytoscape centres a segments edge's
    // label on the middle of its two bends, so the margins move it from there.
    const b = names.get(id);
    if (b !== undefined)
      e.style({
        "text-margin-x": (b.x1 + b.x2) / 2 - (p1.x + p2.x) / 2,
        "text-margin-y": (b.y1 + b.y2) / 2 - (p1.y + p2.y) / 2,
      });
  });
  return new Set(routes.keys());
}

type Sections = LanesOptions["sections"];

/** A section's title as drawn (stylesheet: SIZE.sectionLabel, bold). */
const sectionWidth = (title: string) => textWidth(title, SIZE.sectionLabel) * 1.08;

/** The width the titles of the sections ``items`` (one lane) stand in need; none for a lane that is
 * not in sections. */
const titlesWidth = (items: LaneItem[], sections: Sections): number =>
  Math.max(
    0,
    ...items.flatMap((n) =>
      n.section === undefined || !sections ? [] : [sectionWidth(sections[n.section].title)],
    ),
  );

/** Each section's title over its first node, across its lane. */
function titleSections(cy: Core, opts: LanesOptions): void {
  const items = placedItems(cy, opts.sections);
  for (const lane of opts.lanes)
    (opts.sections ?? []).forEach((s, i) => {
      const own = items.filter((n) => n.lane === lane.id && n.section === i);
      if (own.length === 0) return;
      cy.add({
        group: "nodes",
        data: {
          id: `section:${lane.id}:${s.id}`,
          kind: "section",
          title: s.title,
          w: sectionWidth(s.title),
          h: SECTION_TITLE,
        },
        position: {
          x: own[0].x,
          y: Math.min(...own.map((n) => n.y - n.h / 2)) - NODE_GAP / 2 - SECTION_TITLE / 2,
        },
      });
    });
}

/** The nodes laid out (not a lane's box): each one's lane, section, size and place. */
function placedItems(
  cy: Core,
  sections?: Sections,
): (LaneItem & { lane: string; x: number; y: number })[] {
  const out: (LaneItem & { lane: string; x: number; y: number })[] = [];
  cy.nodes('[kind = "node"], [kind = "more"]').forEach((n) => {
    const p = n.position();
    const named = n.data("section") as string | undefined;
    const section = sections?.findIndex((s) => s.id === named) ?? -1;
    out.push({
      id: n.id(),
      lane: n.data("lane") as string,
      ...(section >= 0 ? { section } : {}),
      w: n.data("w") as number,
      h: n.data("h") as number,
      x: p.x,
      y: p.y,
    });
  });
  return out;
}

/** Each lane boxed round its own nodes and the lines beside it, its title above them. */
function boxLanes(cy: Core, opts: LanesOptions): void {
  const items = placedItems(cy, opts.sections);
  const routes =
    opts.beside === undefined ? new Map<string, At[]>() : besideRoutes(cy, opts.beside);
  const names = [...besideNames(routes, drawnLines(cy)).values()];
  const trackRight = Math.max(
    -Infinity,
    ...[...routes.values()].map((p) => p[1].x),
    ...names.map((b) => b.x2),
  );
  const loops = loopsBeside(cy, opts);
  const at = new Map(items.map((n) => [n.id, n.x]));
  const loopsLeft = drawnLines(cy)
    .filter((k) => loops.has(k.id))
    .map(
      (k) =>
        (at.get(k.source) as number) - (loops.get(k.id) as number) - nameWidth(k.label ?? "") / 2,
    );
  for (const lane of opts.lanes) {
    const inLane = items.filter((n) => n.lane === lane.id);
    if (inLane.length === 0) continue;
    // Its sections' titles are inside it, each centred on the lane.
    const titles = titlesWidth(inLane, opts.sections);
    const titleRoom = titles > 0 ? NODE_GAP / 2 + SECTION_TITLE : 0;
    const nodesLeft = inLane.map((n) => n.x - Math.max(n.w, titles) / 2);
    const x1 = Math.min(...nodesLeft, ...(lane.id === opts.beside ? loopsLeft : [])) - LANE_PAD;
    const nodesRight = Math.max(...inLane.map((n) => n.x + Math.max(n.w, titles) / 2));
    const x2 = (lane.id === opts.beside ? Math.max(nodesRight, trackRight) : nodesRight) + LANE_PAD;
    const own = lane.id === opts.beside ? names : [];
    const y1 =
      Math.min(...inLane.map((n) => n.y - n.h / 2), ...own.map((b) => b.y1)) -
      LANE_PAD -
      LANE_TITLE -
      titleRoom;
    const y2 = Math.max(...inLane.map((n) => n.y + n.h / 2), ...own.map((b) => b.y2)) + LANE_PAD;
    cy.add({
      group: "nodes",
      data: {
        id: `lane:${lane.id}`,
        kind: "lane",
        title: lane.title.toUpperCase(),
        hue: groupHue(lane.id),
        w: x2 - x1,
        h: y2 - y1,
      },
      position: { x: (x1 + x2) / 2, y: (y1 + y2) / 2 },
    });
  }
}
