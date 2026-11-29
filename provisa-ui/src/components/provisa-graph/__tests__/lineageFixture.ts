// Copyright (c) 2026 Kenneth Stott
// Canary: 8428d6de-1484-4f75-9075-aed9afd0ccb1
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2368: a synthetic lineage graph of any size, shaped as the lineage view draws one: relations
// as groups of their fields, in layers from source to output, each field fed by up to ``inputs``
// fields of the ``reach`` layers before it, each line named by its transform. Lines that skip
// layers are what make a layered layout slow: at 20 layers of 5 relations of 10 fields, 3 inputs
// from up to 6 layers back, the flow preset's former options took 50 s.

import type { GraphSpec } from "../model";

const TRANSFORMS = ["", "SUM", "CAST", "UPPER", "COUNT", "COALESCE"];

/** A lineage graph of `layers` layers of `relations` relations of `fields` fields each. */
export function lineageFixture(
  layers: number,
  relations: number,
  fields: number,
  inputs: number,
  reach: number,
): GraphSpec {
  const spec: GraphSpec = { groups: [], nodes: [], edges: [] };
  // A fixed pseudo-random sequence: the same graph every run.
  let seed = 7;
  const next = (n: number) => {
    seed = (seed * 1103515245 + 12345) % 2147483648;
    return seed % n;
  };
  const field = (l: number, r: number, f: number) => `l${l}r${r}f${f}`;
  for (let l = 0; l < layers; l++)
    for (let r = 0; r < relations; r++) {
      const group = `l${l}r${r}`;
      spec.groups!.push({ id: group, label: `stage_${l}.relation_${r}` });
      for (let f = 0; f < fields; f++) {
        const type = l === 0 ? "column" : l === layers - 1 ? "output" : "intermediate";
        spec.nodes.push({ id: field(l, r, f), type, name: `field_${f}`, parent: group });
        if (l === 0) continue;
        for (let k = 0; k < 1 + next(inputs); k++) {
          const from = Math.max(0, l - 1 - next(reach));
          const source = field(from, next(relations), next(fields));
          const id = `${source}->${field(l, r, f)}`;
          if (spec.edges.some((e) => e.id === id)) continue;
          const label = TRANSFORMS[next(TRANSFORMS.length)];
          spec.edges.push({ id, source, target: field(l, r, f), label, arrow: "target" });
        }
      }
    }
  return spec;
}
