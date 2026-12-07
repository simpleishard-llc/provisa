// Copyright (c) 2026 Kenneth Stott
// Canary: c4a92e17-6b3d-4f58-9e01-7d2b5f8a3c69
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2381: the first layout of a result is chosen off screen. The graph stays hidden while
// candidates are computed, and the one with the fewest crossings is applied to the canvas once.
// A later layout keeps its own mode and runs as before.

import { beforeEach, describe, expect, it, vi } from "vitest";
import cytoscape from "cytoscape";
import "../../provisa-graph/core";
import { renderHook, waitFor } from "../../../test-utils/render";
import { useGraphLayout } from "../canvas/use-graph-layout";
import type { CyInstance, CyLayoutOptions } from "../cytoscape-types";
import type { Positions } from "../canvas/layout-crossings";

const fake = vi.hoisted(() => {
  const N = 25;
  const ids = Array.from({ length: N }, (_, i) => `n${i}`);
  // Crossings per seed: seed 3 has the fewest, and none has zero, so all eight are computed.
  const crossings = [5, 3, 1, 4, 2, 6, 3, 2];
  const bySeed = new Map<number, Record<string, { x: number; y: number }>>();
  const seedOf = new Map<object, number>();
  const candidate = (seed: number) => {
    let p = bySeed.get(seed);
    if (!p) {
      p = Object.fromEntries(ids.map((id, i) => [id, { x: seed * 1000 + i * 40, y: seed * 7 }]));
      bySeed.set(seed, p);
      seedOf.set(p, seed);
    }
    return p;
  };
  return { ids, crossings, candidate, seedOf };
});

vi.mock("../canvas/layout-crossings", async (importOriginal) => {
  const real = await importOriginal<typeof import("../canvas/layout-crossings")>();
  return {
    ...real,
    layoutCandidate: vi.fn((_copy: unknown, _opts: unknown, seed: number) => fake.candidate(seed)),
    countCrossings: vi.fn((p: object) => fake.crossings[fake.seedOf.get(p)! - 1]),
  };
});

import { layoutCandidate } from "../canvas/layout-crossings";

/** 25 nodes and 32 edges: a spanning path and seven chords. */
function graph(): CyInstance {
  const edges = fake.ids.slice(1).map((id, i) => [fake.ids[i], id]);
  for (let k = 0; edges.length < 32; k++) edges.push([fake.ids[k], fake.ids[k + 5]]);
  return cytoscape({
    headless: true,
    styleEnabled: true,
    elements: [
      ...fake.ids.map((id) => ({ data: { id, label: "Thing" } })),
      ...edges.map(([s, t], k) => ({ data: { id: `e${k}`, source: s, target: t } })),
    ],
  }) as unknown as CyInstance;
}

const ref = <T>(current: T) => ({ current });

function hook(cy: CyInstance) {
  const refs = {
    cyRef: ref<CyInstance | null>(cy),
    layoutRunningRef: ref(false),
    activeLayoutRef: ref<{ stop: () => void } | null>(null),
    anchoredRef: ref(new Set<string>()),
    portEdgesAddedRef: ref(false),
    nodesRef: ref(new Map()),
    edgesRef: ref(new Map()),
    overlayEdgesRef: ref(new Map()),
    collapsedClustersRef: ref(new Set<string>()),
    clusterLevelRef: ref("none" as const),
    sizeByPropertyRef: ref({}),
    colorOverridesRef: ref({}),
    sizeMultiplierRef: ref({}),
    sizeOverridesRef: ref({}),
    computeHullsRef: ref(() => {}),
  };
  const { result } = renderHook(() => useGraphLayout(refs as never));
  return { refs, result };
}

const visibility = (cy: CyInstance) => {
  const seen = new Set<unknown>();
  cy.elements().forEach((e) => seen.add(e.style("visibility")));
  return [...seen];
};

const positionsOf = (cy: CyInstance): Positions => {
  const out: Positions = {};
  cy.nodes().forEach((n) => (out[n.id()] = { ...n.position() }));
  return out;
};

beforeEach(() => vi.mocked(layoutCandidate).mockClear());

describe("the first layout of a result", () => {
  it("is hidden while candidates are computed, then the best is applied once", async () => {
    const cy = graph();
    const layout = vi.spyOn(cy, "layout");
    const { refs, result } = hook(cy);
    const before = positionsOf(cy);

    result.current.runLayout(undefined, true);

    // Nothing laid out on the canvas yet, and nothing of it shows.
    expect(visibility(cy)).toEqual(["hidden"]);
    expect(positionsOf(cy)).toEqual(before);
    expect(layout).not.toHaveBeenCalled();
    expect(refs.layoutRunningRef.current).toBe(true);

    await waitFor(() => expect(refs.layoutRunningRef.current).toBe(false));

    expect(vi.mocked(layoutCandidate).mock.calls.map((c) => c[2])).toEqual([
      1, 2, 3, 4, 5, 6, 7, 8,
    ]);
    // One layout on the canvas: the winning positions, as they are.
    expect(layout).toHaveBeenCalledTimes(1);
    const opts = layout.mock.calls[0][0] as CyLayoutOptions;
    expect(opts.name).toBe("preset");
    expect(opts.positions).toBe(fake.candidate(3));
    expect(positionsOf(cy)).toEqual(fake.candidate(3));
    expect(visibility(cy)).toEqual(["visible"]);
  });

  it("is never applied to a canvas closed during the search", async () => {
    const cy = graph();
    const layout = vi.spyOn(cy, "layout");
    const { result } = hook(cy);
    result.current.runLayout(undefined, true);
    cy.destroy();
    await waitFor(() => expect(vi.mocked(layoutCandidate)).toHaveBeenCalled());
    await new Promise((r) => setTimeout(r, 50));
    expect(layout).not.toHaveBeenCalled();
    expect(vi.mocked(layoutCandidate)).toHaveBeenCalledTimes(1);
  });
});

describe("a later layout", () => {
  it("runs the force layout on the canvas directly, with no search", () => {
    const cy = graph();
    const layout = vi.spyOn(cy, "layout");
    const { result } = hook(cy);
    result.current.runLayout();
    expect(layoutCandidate).not.toHaveBeenCalled();
    expect(layout).toHaveBeenCalledTimes(1);
    expect((layout.mock.calls[0][0] as CyLayoutOptions).name).toBe("fcose");
    expect(visibility(cy)).toEqual(["visible"]);
  });

  it("keeps the hierarchy mode the user picked, also for a result's first layout", () => {
    const cy = graph();
    const layout = vi.spyOn(cy, "layout");
    const { result } = hook(cy);
    result.current.runLayout("hierarchy", true);
    expect(layoutCandidate).not.toHaveBeenCalled();
    expect((layout.mock.calls[0][0] as CyLayoutOptions).name).not.toBe("fcose");
  });
});
