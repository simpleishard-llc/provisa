// Copyright (c) 2026 Kenneth Stott
// Canary: 8f02db61-b4b1-446d-b171-f9567d138207
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2174 (amended 2026-12-21, GRAPH OPTIONS PER GRAPH): a graph's options -- its hops, Include
// parameterized tables, Include views and 2D/3D -- are kept per browser and per graph
// (graphSettings.ts, under the graph's key: its kind and the term or product it is of) and come
// back when the graph is opened again. An inline graph keeps them under its expanded
// graph's key, so the two open with the same options and a change in either shows in the other.

import { useGraphSettings, type GraphKey } from "../../pages/tables/profile3d/graphSettings";
import { depthOf, depthValue } from "./hops";

/** A choice and its setter, as useWithoutParameterized and useWithoutViews take it. */
type Choice = [boolean, (include: boolean) => void];

export function useGraphOptions(key: GraphKey, opensFlat: boolean, initialDepth: number) {
  const defaults = {
    // REQ-2174: drawn in 2D, laid out flat through a face-on camera.
    flat: opensFlat as boolean,
    // The hops from a focus, as the control holds them (All as "all": JSON has no Infinity).
    depth: depthValue(initialDepth),
    // REQ-2174 (amended 2026-12-05 and 2026-12-17): off until the viewer checks them.
    includeParameterized: false as boolean,
    includeViews: false as boolean,
  };
  const [kept, keep] = useGraphSettings(key, defaults);
  const parameterized: Choice = [
    kept.includeParameterized,
    (on) => keep("includeParameterized", on),
  ];
  const views: Choice = [kept.includeViews, (on) => keep("includeViews", on)];
  return {
    flat: kept.flat,
    setFlat: (on: boolean) => keep("flat", on),
    depth: depthOf(kept.depth),
    setDepth: (d: number) => keep("depth", depthValue(d)),
    parameterized,
    views,
    /** Each option back to its default, under its key; the key's other settings are left. */
    reset: () => {
      keep("flat", defaults.flat);
      keep("depth", defaults.depth);
      keep("includeParameterized", defaults.includeParameterized);
      keep("includeViews", defaults.includeViews);
    },
  };
}
