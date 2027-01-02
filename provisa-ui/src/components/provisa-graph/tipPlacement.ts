// Copyright (c) 2026 Kenneth Stott
// Canary: 6b2e9f4c-1d87-4a3b-9c50-7e8f2a1d4c96
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2239: where a graph's hover card goes: beside what is hovered, covering least of what is
// drawn.

import type { Core, EdgeSingular, NodeSingular } from "./core";
import type { FloatingPosition } from "@mantine/core";

/** A point on the page. */
export interface At {
  x: number;
  y: number;
}

/** A rectangle on the page. */
export interface Box {
  left: number;
  top: number;
  right: number;
  bottom: number;
}

/** What a hover card should stay off: the nodes drawn and the lines between them, on the page. */
export interface DrawnGraph {
  boxes: Box[];
  lines: [At, At][];
}

/** The nodes and lines drawn, on the page: what a card should stay off. */
export function drawnGraph(cy: Core, stage: DOMRect): DrawnGraph {
  const drawn: DrawnGraph = { boxes: [], lines: [] };
  const at = (p: { x: number; y: number }) => ({ x: stage.left + p.x, y: stage.top + p.y });
  cy.elements().forEach((e) => {
    if (e.isNode()) {
      const n = e as unknown as NodeSingular;
      const kind = n.data("kind");
      if (kind !== "node" && kind !== "more") return;
      const b = n.renderedBoundingBox({});
      drawn.boxes.push({
        left: stage.left + b.x1,
        top: stage.top + b.y1,
        right: stage.left + b.x2,
        bottom: stage.top + b.y2,
      });
    } else {
      const k = e as unknown as EdgeSingular;
      drawn.lines.push([at(k.source().renderedPosition()), at(k.target().renderedPosition())]);
    }
  });
  return drawn;
}

const TIP_PLACES: FloatingPosition[] = [
  "right-start",
  "left-start",
  "bottom-start",
  "top-start",
  "right",
  "left",
  "bottom",
  "top",
  "right-end",
  "left-end",
  "bottom-end",
  "top-end",
];
/** The card's distance from the pointer (Tip's offset and arrow) and from the window's edge. */
const TIP_GAP = 8;
const TIP_MARGIN = 4;
/** How far a card aligned with its target's edge reaches past the target's middle at least: its
 * arrow, which points there, stands this far in from its corner. */
const ARROW_INSET = 10;
/** Where a line's card may be attached beside a point of the line: on it, else just off it, so that
 * the corner past the arrow clears a slanted line. */
const NUDGES: At[] = [
  { x: 0, y: 0 },
  { x: 6, y: 6 },
  { x: -6, y: 6 },
  { x: 6, y: -6 },
  { x: -6, y: -6 },
];
/** How much of a line counts as drawn beneath the card: a band this wide, as a node's area. */
const LINE_BAND = 10;

/** The length of the segment ``a``-``b`` inside ``r`` (Liang-Barsky). */
function clipped(a: At, b: At, r: Box): number {
  const dx = b.x - a.x;
  const dy = b.y - a.y;
  let lo = 0;
  let hi = 1;
  for (const [p, q] of [
    [-dx, a.x - r.left],
    [dx, r.right - a.x],
    [-dy, a.y - r.top],
    [dy, r.bottom - a.y],
  ]) {
    if (p === 0) {
      if (q < 0) return 0;
    } else if (p < 0) lo = Math.max(lo, q / p);
    else hi = Math.min(hi, q / p);
  }
  return hi <= lo ? 0 : (hi - lo) * Math.hypot(dx, dy);
}

/** A card of ``size`` beside the ``target`` box covers this box in ``place``. */
function placeBox(
  place: FloatingPosition,
  target: Box,
  size: { width: number; height: number },
): Box {
  const [side, align] = place.split("-") as [string, string | undefined];
  const across = (lo: number, hi: number, length: number) =>
    align === "start"
      ? Math.min(lo, (lo + hi) / 2 - ARROW_INSET)
      : align === "end"
        ? Math.max(hi, (lo + hi) / 2 + ARROW_INSET) - length
        : (lo + hi - length) / 2;
  const left =
    side === "right"
      ? target.right + TIP_GAP
      : side === "left"
        ? target.left - TIP_GAP - size.width
        : across(target.left, target.right, size.width);
  const top =
    side === "bottom"
      ? target.bottom + TIP_GAP
      : side === "top"
        ? target.top - TIP_GAP - size.height
        : across(target.top, target.bottom, size.height);
  return { left, top, right: left + size.width, bottom: top + size.height };
}

/** ``place`` as the tooltip is asked for it in a page read ``dir``: right to left it mirrors a side
 * of left or right, and the start and end of one above or below. */
export function askedPlace(place: FloatingPosition, dir: "ltr" | "rtl"): FloatingPosition {
  if (dir === "ltr") return place;
  const [side, align] = place.split("-");
  if (side === "left" || side === "right")
    return [side === "left" ? "right" : "left", align]
      .filter(Boolean)
      .join("-") as FloatingPosition;
  return (align ? `${side}-${align === "start" ? "end" : "start"}` : side) as FloatingPosition;
}

/** How much of the drawn graph ``r`` covers. */
function covered(r: Box, drawn: DrawnGraph): number {
  let sum = 0;
  for (const b of drawn.boxes) {
    const w = Math.min(r.right, b.right) - Math.max(r.left, b.left);
    const h = Math.min(r.bottom, b.bottom) - Math.max(r.top, b.top);
    if (w > 0 && h > 0) sum += w * h;
  }
  for (const [a, b] of drawn.lines) sum += clipped(a, b, r) * LINE_BAND;
  return sum;
}

const within = (r: Box, bounds: Box) =>
  r.left >= bounds.left + TIP_MARGIN &&
  r.top >= bounds.top + TIP_MARGIN &&
  r.right <= bounds.right - TIP_MARGIN &&
  r.bottom <= bounds.bottom - TIP_MARGIN;

/** The first of TIP_PLACES covering least of the drawn graph, among those ``allowed``; null when
 * none is. */
function leastCovering(
  target: Box,
  size: { width: number; height: number },
  drawn: DrawnGraph,
  allowed: (r: Box) => boolean,
): FloatingPosition | null {
  let best: FloatingPosition | null = null;
  let least = Infinity;
  for (const p of TIP_PLACES) {
    const r = placeBox(p, target, size);
    if (!allowed(r)) continue;
    const c = covered(r, drawn);
    if (c < least) {
      least = c;
      best = p;
    }
  }
  return best;
}

/** Points along ``path``, a card's gap apart at most. */
function along(path: At[]): At[] {
  return path.flatMap((b, i) => {
    if (i === 0) return [b];
    const a = path[i - 1];
    const steps = Math.max(1, Math.ceil(Math.hypot(b.x - a.x, b.y - a.y) / TIP_GAP));
    return Array.from({ length: steps }, (_, k) => ({
      x: a.x + ((b.x - a.x) * (k + 1)) / steps,
      y: a.y + ((b.y - a.y) * (k + 1)) / steps,
    }));
  });
}

/** Where the card of the line drawn along ``path`` goes, hovered at ``pointer``: beside the pointer
 * or, where no place there will do, the nearest point of the line that has one -- inside ``canvas``
 * and off the line itself. Null when no point of the line has such a place. */
export function lineTipPlacement(
  pointer: At,
  path: At[],
  size: { width: number; height: number },
  drawn: DrawnGraph,
  canvas: Box,
): { at: At; place: FloatingPosition } | null {
  const away = (p: At) => Math.hypot(p.x - pointer.x, p.y - pointer.y);
  const offLine = (r: Box) => path.every((b, i) => i === 0 || clipped(path[i - 1], b, r) === 0);
  const points = [pointer, ...along(path).sort((a, b) => away(a) - away(b))].flatMap((p) =>
    NUDGES.map((n) => ({ x: p.x + n.x, y: p.y + n.y })),
  );
  for (const at of points) {
    const target = { left: at.x, top: at.y, right: at.x, bottom: at.y };
    if (!within(target, canvas)) continue;
    const place = leastCovering(target, size, drawn, (r) => within(r, canvas) && offLine(r));
    if (place !== null) return { at, place };
  }
  return null;
}

/** Where beside ``target`` (the node or the point hovered) a card of ``size`` covers least of the
 * drawn graph: the first of TIP_PLACES, among those inside the window, covering fewest nodes and
 * lines. */
export function tipPlacement(
  target: Box,
  size: { width: number; height: number },
  drawn: DrawnGraph,
  win: { width: number; height: number },
): FloatingPosition {
  const window = { left: 0, top: 0, right: win.width, bottom: win.height };
  return leastCovering(target, size, drawn, (r) => within(r, window)) ?? TIP_PLACES[0];
}
