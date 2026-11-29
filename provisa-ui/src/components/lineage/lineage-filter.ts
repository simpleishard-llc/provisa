// Copyright (c) 2026 Kenneth Stott
// Canary: 4b8e2d71-3a69-4c15-b0e4-6f1d9a7c2e38
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2368: the lineage graph's filter, the list pages' search (REQ-2143's web-search syntax) over
// each node's relation, column and kind. It narrows which nodes are drawn; the graph's node cap
// counts what remains.

import type { LineageGraphData } from "../../api/lineage";
import { matchesSearch, searchItems } from "../../lib/searchItems";

/** The graph the filter keeps: the matching nodes and the edges between them; the whole graph for
 * an empty filter. */
export function filterLineage(graph: LineageGraphData, query: string): LineageGraphData {
  const groups = searchItems(query);
  if (groups.length === 0) return graph;
  const nodes = graph.nodes.filter((n) =>
    matchesSearch([n.relation, n.column, n.label, n.kind], groups),
  );
  const kept = new Set(nodes.map((n) => n.id));
  return {
    ...graph,
    nodes,
    edges: graph.edges.filter((e) => kept.has(e.source) && kept.has(e.target)),
  };
}
