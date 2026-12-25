// Copyright (c) 2026 Kenneth Stott
// Canary: 7af91aa0-155a-4a32-9925-2137bef07602
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// A lane diagram laid out by the lanes preset as LaneStage lays it out, headless, for the tests that
// measure what it draws.

import cytoscape from "cytoscape";
import { laneDiagram, type At, type EntityLink } from "../../graph3d/laneDiagram";
import { laneGraph } from "../../graph3d/laneGraph";
import type { GraphData } from "../../graph3d/graphModel";
import type { Core } from "../core";
import type { CyCanvas } from "../cyCanvas";
import { besideRoutes, runLanes, type LanesOptions } from "../lanes";
import { graphElements } from "../model";
import { graphStylesheet } from "../stylesheet";
import { graphTokens } from "../tokens";

const headlessCanvas: CyCanvas = {
  container: null as unknown as HTMLDivElement,
  run(layout, then) {
    layout.one("layoutstop", () => then?.());
    layout.run();
  },
  end(cy) {
    cy.destroy();
  },
};

/** ``data`` laid out as LaneStage lays it out, headless; with ``links``, as the entity map. */
export async function laidOut(data: GraphData, links: EntityLink[] | null = null) {
  const d = laneDiagram(data, data, new Set(), links);
  const graph = laneGraph(
    d,
    (n) => `+${n} columns`,
    (k) => k,
  );
  const opts: LanesOptions = {
    lanes: d.lanes.map((l) => ({ id: l, title: l })),
    beside: d.beside,
  };
  const elements = graphElements(graph);
  const cy = cytoscape({
    headless: true,
    styleEnabled: true,
    elements: elements as unknown as Parameters<typeof cytoscape>[0]["elements"],
    style: graphStylesheet(graphTokens(false)) as unknown as Parameters<
      typeof cytoscape
    >[0]["style"],
  }) as unknown as Core;
  await new Promise<void>((done) =>
    runLanes(
      cy,
      headlessCanvas,
      opts,
      graph.edges.filter((e) => e.overlay),
      done,
    ),
  );
  const at = (id: string): At => cy.getElementById(id).position();
  /** Each line as drawn: the lines inside the term lane by the route beside it, the rest straight. */
  const routes = besideRoutes(cy, d.beside);
  const overlay = new Set(graph.edges.filter((e) => e.overlay).map((e) => e.id));
  return { d, cy, at, route: (id: string) => routes.get(id), overlay };
}
