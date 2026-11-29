// Copyright (c) 2026 Kenneth Stott
// Canary: c8003cb7-16c0-4576-934b-4c0f8415ae7e
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2368 (the aim is 5000 nodes): the lineage flow preset lays a large graph out fast, with the
// layered options measured for it, and in a Web Worker, so the page never freezes; the drawing
// still reads: every line runs left to right between the nodes it joins, each field inside its
// relation's box, no two boxes on each other.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cytoscape, type Core } from "../core";
import type { RunningLayout } from "../cyCanvas";
import { LAYOUT_FAIL } from "../elkLayout";
import { elkWorker } from "../elkWorker";
import { FLOW_SCALE_OPTIONS, flowLayout, layerGap } from "../flow";
import { graphElements, type GraphSpec } from "../model";
import { graphStylesheet } from "../stylesheet";
import { graphTokens } from "../tokens";
import { lineageFixture } from "./lineageFixture";
import { PageWorker } from "./pageWorker";

beforeEach(() => {
  PageWorker.made = [];
  vi.stubGlobal("Worker", PageWorker);
});
afterEach(() => vi.unstubAllGlobals());

function drawn(spec: GraphSpec): Core {
  return cytoscape({
    headless: true,
    styleEnabled: true,
    elements: graphElements(spec) as unknown as Parameters<typeof cytoscape>[0]["elements"],
    style: graphStylesheet(graphTokens(false)) as unknown as Parameters<
      typeof cytoscape
    >[0]["style"],
  }) as Core;
}

/** The flow preset run on `cy`, to its end; the milliseconds it took. */
function laidOut(cy: Core): Promise<number> {
  const gap = layerGap(cy.edges().map((e) => (e.data("label") as string) ?? ""));
  const layout = cy.layout(
    flowLayout(cy.elements(), gap) as unknown as Parameters<Core["layout"]>[0],
  ) as unknown as RunningLayout;
  return new Promise((resolve, reject) => {
    const started = performance.now();
    layout.one("layoutstop", () => resolve(performance.now() - started));
    layout.one(LAYOUT_FAIL, (_evt, error) => reject(error));
    layout.run();
  });
}

/** The drawing reads: lines left to right, fields in their relation's box, no boxes overlapping. */
function expectReadable(cy: Core) {
  cy.edges().forEach((e) => {
    expect(e.source().position("x")).toBeLessThan(e.target().position("x"));
  });
  const fields = cy.nodes('[kind = "node"]');
  fields.forEach((n) => {
    const box = n.boundingBox({ includeLabels: false });
    const group = n.parent().boundingBox({ includeLabels: false });
    expect(box.x1).toBeGreaterThanOrEqual(group.x1);
    expect(box.x2).toBeLessThanOrEqual(group.x2);
    expect(box.y1).toBeGreaterThanOrEqual(group.y1);
    expect(box.y2).toBeLessThanOrEqual(group.y2);
  });
  const groups = cy.nodes('[kind = "group"]').map((g) => g.boundingBox({ includeLabels: false }));
  const sorted = groups.sort((p, q) => p.x1 - q.x1);
  for (let i = 0; i < sorted.length; i++)
    for (let j = i + 1; j < sorted.length && sorted[j].x1 < sorted[i].x2; j++) {
      const [p, q] = [sorted[i], sorted[j]];
      expect(p.y1 < q.y2 && q.y1 < p.y2, "two relations' boxes overlap").toBe(false);
    }
}

describe("the lineage flow preset at scale", () => {
  it("carries the layered options measured for large graphs and a Web Worker", () => {
    const layout = flowLayout(undefined, 72);
    expect(layout.elk).toMatchObject({
      "elk.layered.nodePlacement.strategy": "BRANDES_KOEPF",
      "elk.layered.thoroughness": "1",
      "elk.layered.considerModelOrder.strategy": "NONE",
      "elk.layered.crossingMinimization.hierarchicalSweepiness": "0.1",
    });
    expect(layout.elk).toMatchObject(FLOW_SCALE_OPTIONS);
    expect(layout.workerFactory).toBe(elkWorker);
  });

  it("lays out in a Web Worker running elkjs's worker script, ended when ELK answers", async () => {
    const cy = drawn(lineageFixture(3, 2, 3, 2, 1));
    await laidOut(cy);
    expect(PageWorker.made).toHaveLength(1);
    const [worker] = PageWorker.made;
    expect(worker.url).toMatch(/elk-worker\.min\.js/);
    expect(worker.sent).toContain("layout");
    expect(worker.terminated).toBe(true);
    expectReadable(cy);
    cy.destroy();
  });

  it("lays a 1000-node lineage graph out in under 3 s, and it still reads", async () => {
    const spec = lineageFixture(20, 5, 10, 3, 6);
    expect(spec.nodes).toHaveLength(1000);
    const cy = drawn(spec);
    const ms = await laidOut(cy);
    expect(PageWorker.made).toHaveLength(1);
    expect(ms).toBeLessThan(3000);
    expectReadable(cy);
    cy.destroy();
  });
});
