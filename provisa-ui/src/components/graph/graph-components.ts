// Copyright (c) 2026 Kenneth Stott
// Canary: b3045d10-0504-4817-895e-64e2ed9f44eb
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import type { GEdge, GNode } from "./graph-model";

/** The connected component each of a graph's nodes is in, by its key in ``nodes``: numbered from 1, the
 *  largest first, those of one size in the order their first nodes came. Two nodes are in one
 *  component when relationships join them, whichever way each points and whatever they pass
 *  through: a node of ``edges`` that is not among ``nodes`` joins its neighbours, unnumbered. */
export function componentNumbers(
  nodes: ReadonlyMap<string, GNode>,
  edges: ReadonlyMap<string, GEdge>,
): Map<string, number> {
  const idOf = (n: GNode): string => `${n.label}:${n.id}`;
  const parent = new Map<string, string>();
  const rootOf = (key: string): string => {
    let root = key;
    for (let up = parent.get(root); up !== undefined; up = parent.get(root)) root = up;
    // Each node passed points at the root, so the next walk from it is one step.
    for (let at = key; at !== root;) {
      const up = parent.get(at)!;
      parent.set(at, root);
      at = up;
    }
    return root;
  };
  edges.forEach((e) => {
    const from = rootOf(idOf(e.startNode));
    const to = rootOf(idOf(e.endNode));
    if (from !== to) parent.set(from, to);
  });
  const members = new Map<string, string[]>();
  nodes.forEach((n, key) => {
    const root = rootOf(idOf(n));
    const held = members.get(root);
    if (held) held.push(key);
    else members.set(root, [key]);
  });
  const numbers = new Map<string, number>();
  [...members.values()]
    .sort((a, b) => b.length - a.length)
    .forEach((keys, i) => keys.forEach((key) => numbers.set(key, i + 1)));
  return numbers;
}
