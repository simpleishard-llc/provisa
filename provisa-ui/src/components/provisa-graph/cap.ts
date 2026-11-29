// Copyright (c) 2026 Kenneth Stott
// Canary: cb515eec-c39f-46c4-9bcc-8963894148bd
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import type { GraphSpec } from "./model";

/** REQ-2368: the most nodes each kind of graph draws, one table for every graph that adopts the
 * cap. Each is measured (GRAPH-SCALE-BENCH): the largest count at which that graph still lays out,
 * first draws, and pans and zooms smoothly on a typical laptop. Over its cap a graph draws nothing
 * and its canvas says how many nodes the view holds, with the view's ways down. */
export const GRAPH_NODE_CAPS = {
  erd: 300,
  lineage: 250,
  ontology2d: 1500,
  ontology3d: 600,
} as const;

export type CappedGraph = keyof typeof GRAPH_NODE_CAPS;

/** The nodes a graph would draw, against its cap: its boxes, a fold node included. */
export const graphNodeCount = (graph: GraphSpec): number => graph.nodes.length;
