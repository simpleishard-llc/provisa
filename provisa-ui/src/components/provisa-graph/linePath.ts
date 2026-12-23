// Copyright (c) 2026 Kenneth Stott
// Canary: e80c2b46-93d7-4f1a-85e6-0a4b7d1f3c92
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2239: a line as the canvas draws it -- straight, bent or curved -- as points on the page: what
// a card stays off.

import type { EdgeSingular } from "./core";
import type { At } from "./tipPlacement";

/** How many straight pieces a curve is measured by. */
const CURVE_STEPS = 12;

/** Where the canvas is on the page, and how its drawing is moved and scaled in it. */
export interface CanvasView {
  zoom: number;
  pan: At;
  stage: { left: number; top: number };
}

/** The line ``edge`` as it is drawn, on the page: its ends and its turns, a curve in short pieces. */
export function linePath(
  edge: Pick<EdgeSingular, "sourceEndpoint" | "targetEndpoint" | "segmentPoints" | "controlPoints">,
  { zoom, pan, stage }: CanvasView,
): At[] {
  const to = edge.targetEndpoint();
  // Cytoscape answers undefined, which its types do not say, for a line of the other kind (a
  // straight one has neither); its rendered* readers throw there.
  const turns = (edge.segmentPoints() as At[] | undefined) ?? [];
  const controls = (edge.controlPoints() as At[] | undefined) ?? [];
  const path: At[] = [edge.sourceEndpoint(), ...turns];
  // Quadratic curves, one a control point, meeting halfway between two controls.
  controls.forEach((c, i) => {
    const a = path[path.length - 1];
    const next = controls[i + 1];
    const b = next ? { x: (c.x + next.x) / 2, y: (c.y + next.y) / 2 } : to;
    for (let k = 1; k <= CURVE_STEPS; k++) {
      const u = k / CURVE_STEPS;
      const mix = (p: number, q: number, r: number) =>
        (1 - u) * (1 - u) * p + 2 * (1 - u) * u * q + u * u * r;
      path.push({ x: mix(a.x, c.x, b.x), y: mix(a.y, c.y, b.y) });
    }
  });
  if (controls.length === 0) path.push(to);
  return path.map((p) => ({
    x: stage.left + p.x * zoom + pan.x,
    y: stage.top + p.y * zoom + pan.y,
  }));
}
