// Copyright (c) 2026 Kenneth Stott
// Canary: 4a6d1e05-b7f2-49c8-9e31-c80f52d7a6b3
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2239: a line's points on the page, for each way the canvas draws one. Cytoscape answers
// undefined for the points of a kind the line is not, as this stand-in does.

import { describe, expect, it } from "vitest";
import { linePath } from "../linePath";
import type { At } from "../tipPlacement";

const VIEW = { zoom: 2, pan: { x: 10, y: 20 }, stage: { left: 100, top: 200 } };
const edge = (points: { segments?: At[]; controls?: At[] }) =>
  ({
    sourceEndpoint: () => ({ x: 0, y: 0 }),
    targetEndpoint: () => ({ x: 100, y: 0 }),
    segmentPoints: () => points.segments,
    controlPoints: () => points.controls,
  }) as unknown as Parameters<typeof linePath>[0];

describe("a line's points on the page", () => {
  it("are a straight line's two ends", () => {
    expect(linePath(edge({}), VIEW)).toEqual([
      { x: 110, y: 220 },
      { x: 310, y: 220 },
    ]);
  });

  it("are a right-angled line's ends and turns", () => {
    const segments = [
      { x: 50, y: 0 },
      { x: 50, y: 30 },
    ];
    expect(linePath(edge({ segments }), VIEW)).toEqual([
      { x: 110, y: 220 },
      { x: 210, y: 220 },
      { x: 210, y: 280 },
      { x: 310, y: 220 },
    ]);
  });

  it("follow a curve, which passes halfway to its control point", () => {
    const path = linePath(edge({ controls: [{ x: 50, y: 40 }] }), VIEW);
    expect(path[0]).toEqual({ x: 110, y: 220 });
    expect(path[path.length - 1]).toEqual({ x: 310, y: 220 });
    expect(path).toContainEqual({ x: 210, y: 260 });
  });
});
