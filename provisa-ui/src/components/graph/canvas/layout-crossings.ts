// Copyright (c) 2026 Kenneth Stott
// Canary: 3f7a2c91-58de-4b0e-a6d4-e1c9b82f4a07
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// A graph opens laid out with the fewest edge crossings found (REQ-2381): several candidate
// layouts are computed off screen from different seeds, each is scored by its crossings, and only
// the best is shown. The search ends at the first layout with no crossings, after
// MAX_CANDIDATES, or when LAYOUT_BUDGET_MS is spent, whichever comes first.

import { cytoscape } from "../../provisa-graph/core";
import type { CyInstance, CyLayoutOptions } from "../cytoscape-types";

/** The time the search may take before the best layout found so far is shown. */
export const LAYOUT_BUDGET_MS = 1500;
/** The most candidate layouts computed for one graph. */
export const MAX_CANDIDATES = 8;

export type Point = { x: number; y: number };
export type Positions = Record<string, Point>;

/** The sign of the turn p -> q -> r: positive left, negative right, 0 collinear. */
function orient(p: Point, q: Point, r: Point): number {
  const v = (q.x - p.x) * (r.y - p.y) - (q.y - p.y) * (r.x - p.x);
  return v > 0 ? 1 : v < 0 ? -1 : 0;
}

/** Whether two straight segments cross properly: each one's ends lie strictly on opposite sides of
 * the other. Segments that only touch, or lie on one line, do not cross. */
export function segmentsCross(a: Point, b: Point, c: Point, d: Point): boolean {
  return orient(a, b, c) * orient(a, b, d) < 0 && orient(c, d, a) * orient(c, d, b) < 0;
}

/** The number of pairs of edges, drawn straight between their ends' positions, that cross.
 * Edges that share an end never count as crossing each other. A self-loop is not a segment, and
 * parallel edges (the same two ends, either way round) are drawn as one segment. */
export function countCrossings(
  positions: Positions,
  edges: ReadonlyArray<readonly [string, string]>,
): number {
  const seen = new Set<string>();
  const segs: Array<[string, string]> = [];
  for (const [s, t] of edges) {
    if (s === t) continue;
    const key = s < t ? `${s}\u0000${t}` : `${t}\u0000${s}`;
    if (seen.has(key)) continue;
    seen.add(key);
    segs.push([s, t]);
  }
  const at = (id: string): Point => {
    const p = positions[id];
    if (!p) throw new Error(`countCrossings: no position for node ${id}`);
    return p;
  };
  let crossings = 0;
  for (let i = 0; i < segs.length; i++) {
    const [s1, t1] = segs[i];
    const a = at(s1);
    const b = at(t1);
    for (let j = i + 1; j < segs.length; j++) {
      const [s2, t2] = segs[j];
      if (s2 === s1 || s2 === t1 || t2 === s1 || t2 === t1) continue;
      if (segmentsCross(a, b, at(s2), at(t2))) crossings++;
    }
  }
  return crossings;
}

/** A seeded PRNG (mulberry32): the same seed gives the same sequence in [0, 1). */
export function seededRandom(seed: number): () => number {
  let s = seed >>> 0;
  return () => {
    s = (s + 0x6d2b79f5) >>> 0;
    let t = s;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

export interface CandidateSearch<P> {
  /** The most candidates computed. */
  maxCandidates: number;
  budgetMs: number;
  now: () => number;
  /** The layout computed from ``seed`` (1, 2, ...). */
  candidate: (seed: number) => P;
  crossings: (candidate: P) => number;
  /** Lets the page run between two candidates. */
  nextTurn: () => Promise<void>;
  /** The graph the search is for is gone: stop and show nothing. */
  cancelled: () => boolean;
}

export interface Best<P> {
  layout: P;
  crossings: number;
  /** How many candidates were computed. */
  tried: number;
}

/** The candidate with the fewest crossings (the first of equals). At least one candidate is
 * computed; the search stops at a candidate with no crossings, after ``maxCandidates``, or once
 * ``budgetMs`` has passed since it began. Null when it was cancelled. */
export async function fewestCrossings<P>(search: CandidateSearch<P>): Promise<Best<P> | null> {
  const start = search.now();
  let best: { layout: P; crossings: number } | null = null;
  let tried = 0;
  for (let seed = 1; seed <= search.maxCandidates; seed++) {
    if (search.cancelled()) return null;
    const layout = search.candidate(seed);
    const crossings = search.crossings(layout);
    tried = seed;
    if (best === null || crossings < best.crossings) best = { layout, crossings };
    if (crossings === 0) break;
    if (search.now() - start >= search.budgetMs) break;
    if (seed < search.maxCandidates) await search.nextTurn();
  }
  if (search.cancelled()) return null;
  if (best === null) throw new Error("fewestCrossings: maxCandidates must be at least 1");
  return { ...best, tried };
}

/** The [source, target] ids of every edge of ``cy``. */
export function edgeEnds(cy: CyInstance): Array<[string, string]> {
  return cy
    .edges()
    .map((e) => [e.source().id() as string, e.target().id() as string] as [string, string]);
}

/** Every node's position in ``cy``. */
export function nodePositions(cy: CyInstance): Positions {
  const out: Positions = {};
  cy.nodes().forEach((n) => {
    const { x, y } = n.position();
    out[n.id() as string] = { x, y };
  });
  return out;
}

/** An off-screen copy of ``cy``: its elements, with no renderer and no listeners of the canvas.
 * Each node keeps the size it has on the canvas (a group its padding), which is what the layout
 * spaces nodes by; the canvas's stylesheet maps sizes through functions, which do not copy. */
export function offscreenCopy(cy: CyInstance): CyInstance {
  const live = cy as unknown as { elements(): { jsons(): unknown[] } };
  const copy = cytoscape({
    headless: true,
    styleEnabled: true,
    elements: live.elements().jsons() as never,
  }) as unknown as CyInstance;
  copy.batch(() => {
    cy.nodes().forEach((n) => {
      const twin = copy.getElementById(n.id() as string);
      if ((n as unknown as { isParent(): boolean }).isParent())
        twin.style("padding", n.style("padding"));
      else twin.style({ width: n.width(), height: n.height() });
    });
  });
  return copy;
}

/** The layout ``opts`` computes on ``copy`` when its random draws come from ``seed``. fcose
 * takes no seed of its own and draws from Math.random (its spectral start), so Math.random is the
 * seeded generator for the length of the run, which is synchronous (animate: false), and is put
 * back after it. A seed thus always gives the same candidate. */
export function layoutCandidate(copy: CyInstance, opts: CyLayoutOptions, seed: number): Positions {
  const ownRandom = Math.random;
  Math.random = seededRandom(seed);
  try {
    copy.layout({ ...opts, randomize: true, animate: false, fit: false }).run();
  } finally {
    Math.random = ownRandom;
  }
  return nodePositions(copy);
}
