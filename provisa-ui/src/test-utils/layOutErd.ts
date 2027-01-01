// Copyright (c) 2026 Kenneth Stott
// Canary: 8f3b61d2-5a07-4e9c-b4d8-1c6e90a7f253
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// An ERD laid out as its graph (ProvisaGraph's layered preset) lays it out, on a headless canvas.

import cytoscape from "cytoscape";
import type { ColumnDetail, ErdElements } from "../components/erd/erd-model";
import { erdGraph } from "../components/erd/erd-graph";
import { graphElements } from "../components/provisa-graph/model";
import { graphStylesheet } from "../components/provisa-graph/stylesheet";
import { graphTokens } from "../components/provisa-graph/tokens";
import { GROUPED_ELK_LAYOUT } from "../components/provisa-graph/presets";
import provisaElk, { LAYOUT_FAIL, PROVISA_ELK } from "../components/provisa-graph/elkLayout";
import type { RunningLayout } from "../components/provisa-graph/cyCanvas";
import { arrangeLayered, nodesWithEdges } from "../components/provisa-graph/arrange";
import type { CyInstance } from "../components/graph/cytoscape-types";
import type { ListedTable } from "../types/admin";

// The layout the ERD's graph runs: Provisa's own ELK adapter.
if (!(cytoscape as unknown as (type: string, name: string) => unknown)("layout", PROVISA_ELK)) {
  cytoscape.use(provisaElk as unknown as Parameters<typeof cytoscape.use>[0]);
}

export interface LayOutOptions {
  columnDetail: ColumnDetail;
  gridSnap: number;
  aspectRatio: number;
  showOrphans?: boolean;
}

/** `erd` with its orphans hidden, laid out by ELK, then arranged. */
export async function layOutErd(
  erd: ErdElements,
  tables: ListedTable[],
  { columnDetail, gridSnap, aspectRatio, showOrphans = true }: LayOutOptions,
): Promise<CyInstance> {
  const elements = graphElements(erdGraph(erd, tables), columnDetail);
  const cy = cytoscape({
    headless: true,
    styleEnabled: true,
    elements: elements as unknown as Parameters<typeof cytoscape>[0]["elements"],
    style: graphStylesheet(graphTokens(true)) as unknown as Parameters<
      typeof cytoscape
    >[0]["style"],
  }) as unknown as CyInstance;
  const connected = nodesWithEdges(cy);
  cy.nodes(".pg-node").forEach((n) => {
    if (!connected.has((n as { id(): string }).id())) n.style("display", "none");
  });
  const layout = cy.layout(GROUPED_ELK_LAYOUT) as unknown as RunningLayout;
  // A failed layout fails the test, with ELK's error, rather than leaving it waiting.
  const stopped = new Promise<void>((resolve, reject) => {
    layout.one(LAYOUT_FAIL, (_evt, error) => reject(error));
    layout.one("layoutstop", () => resolve());
  });
  layout.run();
  await stopped;
  arrangeLayered(cy, { gridSnap, showOrphans, aspectRatio });
  return cy;
}
