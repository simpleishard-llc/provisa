// Copyright (c) 2026 Kenneth Stott
// Canary: 8e1d4b63-27f9-4c0a-b5e2-9a6f3c71d8e4
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2381: a graph opens laid out with the fewest edge crossings found. The crossing count, the
// search over seeded candidates, and the seeded candidate layout itself.

import { describe, expect, it, vi } from "vitest";
import cytoscape from "cytoscape";
import "../../provisa-graph/core";
import { LAYOUT_OPTIONS } from "../canvas/canvas-types";
import type { CyInstance } from "../cytoscape-types";
import {
  countCrossings,
  edgeEnds,
  fewestCrossings,
  layoutCandidate,
  seededRandom,
  segmentsCross,
  type CandidateSearch,
  type Positions,
} from "../canvas/layout-crossings";

const P = (x: number, y: number) => ({ x, y });

describe("segmentsCross", () => {
  it("an X crosses", () => {
    expect(segmentsCross(P(0, 0), P(10, 10), P(0, 10), P(10, 0))).toBe(true);
  });
  it("parallel and apart segments do not cross", () => {
    expect(segmentsCross(P(0, 0), P(10, 0), P(0, 5), P(10, 5))).toBe(false);
  });
  it("segments whose lines cross beyond their ends do not cross", () => {
    expect(segmentsCross(P(0, 0), P(4, 4), P(10, 0), P(6, 4))).toBe(false);
  });
  it("a segment ending on another (a T) does not cross it", () => {
    expect(segmentsCross(P(0, 0), P(10, 0), P(5, 0), P(5, 10))).toBe(false);
  });
  it("collinear segments, overlapping or not, do not cross", () => {
    expect(segmentsCross(P(0, 0), P(10, 0), P(5, 0), P(15, 0))).toBe(false);
    expect(segmentsCross(P(0, 0), P(4, 0), P(6, 0), P(10, 0))).toBe(false);
  });
});

describe("countCrossings", () => {
  // A square a b / d c with both diagonals.
  const square: Positions = { a: P(0, 0), b: P(10, 0), c: P(10, 10), d: P(0, 10) };

  it("counts the two diagonals of a square once", () => {
    expect(
      countCrossings(square, [
        ["a", "c"],
        ["b", "d"],
      ]),
    ).toBe(1);
  });

  it("a square's sides do not cross", () => {
    expect(
      countCrossings(square, [
        ["a", "b"],
        ["b", "c"],
        ["c", "d"],
        ["d", "a"],
      ]),
    ).toBe(0);
  });

  it("edges sharing an endpoint never cross, even when they overlap on one line", () => {
    const pos: Positions = { a: P(0, 0), b: P(10, 0), c: P(20, 0) };
    expect(
      countCrossings(pos, [
        ["a", "b"],
        ["a", "c"],
      ]),
    ).toBe(0);
  });

  it("collinear edges between four nodes do not cross", () => {
    const pos: Positions = { a: P(0, 0), b: P(10, 0), c: P(5, 0), d: P(15, 0) };
    expect(
      countCrossings(pos, [
        ["a", "b"],
        ["c", "d"],
      ]),
    ).toBe(0);
  });

  it("a self-loop is not a segment", () => {
    expect(
      countCrossings(square, [
        ["a", "a"],
        ["b", "d"],
        ["c", "c"],
      ]),
    ).toBe(0);
  });

  it("parallel edges, either way round, are one segment", () => {
    expect(
      countCrossings(square, [
        ["a", "c"],
        ["c", "a"],
        ["a", "c"],
        ["b", "d"],
      ]),
    ).toBe(1);
  });

  it("an edge to a node with no position is an error", () => {
    expect(() =>
      countCrossings(square, [
        ["a", "z"],
        ["b", "d"],
      ]),
    ).toThrow(/no position for node z/);
  });
});

describe("seededRandom", () => {
  it("the same seed gives the same sequence, in [0, 1)", () => {
    const a = seededRandom(7);
    const b = seededRandom(7);
    const xs = Array.from({ length: 20 }, () => a());
    expect(Array.from({ length: 20 }, () => b())).toEqual(xs);
    for (const x of xs) {
      expect(x).toBeGreaterThanOrEqual(0);
      expect(x).toBeLessThan(1);
    }
    expect(seededRandom(8)()).not.toBe(xs[0]);
  });
});

/** A search over fixed crossing counts, one per seed, on a clock that advances ``step`` ms per
 * candidate. */
function search(
  counts: number[],
  over: Partial<CandidateSearch<number>> = {},
  step = 0,
): { s: CandidateSearch<number>; seeds: number[] } {
  let clock = 0;
  const seeds: number[] = [];
  const s: CandidateSearch<number> = {
    maxCandidates: counts.length,
    budgetMs: 1500,
    now: () => clock,
    candidate: (seed) => {
      seeds.push(seed);
      clock += step;
      return seed;
    },
    crossings: (seed) => counts[seed - 1],
    nextTurn: () => Promise.resolve(),
    cancelled: () => false,
    ...over,
  };
  return { s, seeds };
}

describe("fewestCrossings", () => {
  it("picks the candidate with the fewest crossings, the first of equals", async () => {
    const { s, seeds } = search([4, 2, 5, 2, 3]);
    expect(await fewestCrossings(s)).toEqual({ layout: 2, crossings: 2, tried: 5 });
    expect(seeds).toEqual([1, 2, 3, 4, 5]);
  });

  it("stops at the first candidate with no crossings", async () => {
    const { s, seeds } = search([3, 0, 1, 0]);
    expect(await fewestCrossings(s)).toEqual({ layout: 2, crossings: 0, tried: 2 });
    expect(seeds).toEqual([1, 2]);
  });

  it("stops once the budget is spent, with the best found so far", async () => {
    // 400 ms a candidate on a 1000 ms budget: the third ends at 1200 ms, and no fourth starts.
    const { s, seeds } = search([5, 3, 4, 1, 0], { budgetMs: 1000 }, 400);
    expect(await fewestCrossings(s)).toEqual({ layout: 2, crossings: 3, tried: 3 });
    expect(seeds).toEqual([1, 2, 3]);
  });

  it("computes one candidate even when it alone outlasts the budget", async () => {
    const { s, seeds } = search([6, 1], { budgetMs: 100 }, 5000);
    expect(await fewestCrossings(s)).toEqual({ layout: 1, crossings: 6, tried: 1 });
    expect(seeds).toEqual([1]);
  });

  it("yields to the page between candidates, not after the last", async () => {
    const nextTurn = vi.fn(() => Promise.resolve());
    const { s } = search([2, 2, 2], { nextTurn });
    await fewestCrossings(s);
    expect(nextTurn).toHaveBeenCalledTimes(2);
  });

  it("a cancelled search shows nothing", async () => {
    let gone = false;
    const { s, seeds } = search([3, 2, 1], {
      cancelled: () => gone,
      nextTurn: () => {
        gone = true;
        return Promise.resolve();
      },
    });
    expect(await fewestCrossings(s)).toBeNull();
    expect(seeds).toEqual([1]);
  });
});

/** A connected graph of ``n`` nodes and ``m`` edges, the same for a seed. */
function randomGraph(n: number, m: number, seed: number) {
  const r = seededRandom(seed);
  const pairs = new Set<string>();
  for (let i = 1; i < n; i++) pairs.add(`${Math.floor(r() * i)}-${i}`);
  while (pairs.size < m) {
    const a = Math.floor(r() * n);
    const b = Math.floor(r() * n);
    if (a !== b) pairs.add(`${Math.min(a, b)}-${Math.max(a, b)}`);
  }
  return [
    ...Array.from({ length: n }, (_, i) => ({ data: { id: `n${i}` } })),
    ...[...pairs].map((p, k) => {
      const [a, b] = p.split("-");
      return { data: { id: `e${k}`, source: `n${a}`, target: `n${b}` } };
    }),
  ];
}

describe("layoutCandidate", () => {
  const headless = () =>
    cytoscape({
      headless: true,
      styleEnabled: true,
      elements: randomGraph(25, 32, 1002) as never,
    }) as unknown as CyInstance;

  it("a seed always lays out the same graph the same way, and Math.random is put back", () => {
    const ownRandom = Math.random;
    const a = layoutCandidate(headless(), LAYOUT_OPTIONS.force, 3);
    const b = layoutCandidate(headless(), LAYOUT_OPTIONS.force, 3);
    expect(b).toEqual(a);
    expect(Math.random).toBe(ownRandom);
    expect(layoutCandidate(headless(), LAYOUT_OPTIONS.force, 4)).not.toEqual(a);
  });

  it("the best of the candidates has no more crossings than any of them", async () => {
    const cy = headless();
    const ends = edgeEnds(cy);
    const all: number[] = [];
    const best = await fewestCrossings({
      maxCandidates: 8,
      budgetMs: Number.POSITIVE_INFINITY,
      now: () => 0,
      candidate: (seed) => layoutCandidate(cy, LAYOUT_OPTIONS.force, seed),
      crossings: (p) => {
        const c = countCrossings(p, ends);
        all.push(c);
        return c;
      },
      nextTurn: () => Promise.resolve(),
      cancelled: () => false,
    });
    expect(best!.crossings).toBe(Math.min(...all));
  });
});
