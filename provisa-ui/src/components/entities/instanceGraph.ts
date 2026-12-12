// Copyright (c) 2026 Kenneth Stott
// Canary: 97792fcb-e8d8-46b1-b912-0597206a1ea2
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2281 (amended 2026-12-03): what the instance graph draws -- the hub row it opens on and, for
// each row expanded, its neighbours one hop out. Collapsing a row draws again only what is still
// reached from the first. Parallel edges between two rows are one line with their count.

import type { Branch, HubEdge, HubRow, Neighbour } from "../../api/entityInstances";
import type { GraphEdgeSpec, GraphNodeSpec, GraphSpec } from "../provisa-graph/model";

/** One way out of an expanded row, as far as it is read. */
export interface Hop {
  branch: Branch;
  neighbours: Neighbour[];
  /** There are more neighbours this way than are read. */
  more: boolean;
}

/** The rows expanded, by node id, each with its ways out. */
export type Expanded = ReadonlyMap<string, readonly Hop[]>;

/** A line drawn: the edges of one type from one row to another. */
export interface InstanceEdge {
  edge: HubEdge;
  from: HubRow;
  to: HubRow;
  count: number;
}

export interface InstanceGraph {
  spec: GraphSpec;
  rows: ReadonlyMap<string, HubRow>;
  edges: ReadonlyMap<string, InstanceEdge>;
}

export const rowId = (row: HubRow): string => `${row.entity}|${row.key}`;

/** What a row is called: its display name, else its key (a row no source names has none). */
export const rowName = (row: HubRow): string => row.name ?? row.key;

export interface InstanceLabels {
  edge: (type: string, count: number) => string;
  more: (type: string) => string;
}

/** The fold node standing for the neighbours of ``hop`` not read. */
const moreId = (id: string, hop: number): string => `more|${hop}|${id}`;

export function instanceGraph(
  root: HubRow,
  expanded: Expanded,
  labels: InstanceLabels,
): InstanceGraph {
  const rows = new Map<string, HubRow>([[rowId(root), root]]);
  const edges = new Map<string, InstanceEdge>();
  const folds: { node: GraphNodeSpec; edge: GraphEdgeSpec }[] = [];
  // A Map is walked in insertion order, rows added on the way included: breadth first.
  for (const [id, row] of rows)
    for (const [i, hop] of (expanded.get(id) ?? []).entries()) {
      const { edge, way } = hop.branch;
      for (const n of hop.neighbours) {
        const other = rowId(n.row);
        if (!rows.has(other)) rows.set(other, n.row);
        const [from, to] = way === "out" ? [row, n.row] : [n.row, row];
        // The line is the same read from either end, so it is drawn once.
        edges.set(`${edge.type}|${rowId(from)}|${rowId(to)}`, { edge, from, to, count: n.edges });
      }
      if (hop.more)
        folds.push({
          node: {
            id: moreId(id, i),
            type: "more",
            kind: "more",
            name: labels.more(edge.type),
            data: { row: id, hop: i },
          },
          edge: { id: `line|${moreId(id, i)}`, source: id, target: moreId(id, i), dashed: true },
        });
    }
  return {
    rows,
    edges,
    spec: {
      nodes: [
        ...[...rows].map(([id, row]): GraphNodeSpec => ({
          id,
          type: "record",
          name: rowName(row),
          lines: [{ text: row.entity, key: true }],
        })),
        ...folds.map((f) => f.node),
      ],
      edges: [
        ...[...edges].map(([id, e]): GraphEdgeSpec => ({
          id,
          source: rowId(e.from),
          target: rowId(e.to),
          label: labels.edge(e.edge.type, e.count),
          arrow: "target",
        })),
        ...folds.map((f) => f.edge),
      ],
    },
  };
}
