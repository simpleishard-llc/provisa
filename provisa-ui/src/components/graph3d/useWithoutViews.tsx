// Copyright (c) 2026 SimpleIsHard LLC
// Canary: b83decb9-8588-496c-af2e-1e998d8ef3fa
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2174 (amended 2026-12-17, VIEWS IN GRAPHS): the context graphs draw a term's groundings
// through base tables only, and a view only where it computes a value, unless the viewer includes
// views; the node the graph is centred on is always drawn. The checkbox, with how many views it
// left out, goes beside Include parameterized tables.

import { useMemo, type ReactNode } from "react";
import { IncludeToggle } from "../provisa-graph/IncludeToggle";
import { withoutViews, type GraphData } from "./graphModel";

export function useWithoutViews(
  data: GraphData,
  centres: Iterable<string>,
  testId: string,
  /** Whether they are drawn, and its setter: the graph's own option, kept per graph. */
  [include, setInclude]: [boolean, (include: boolean) => void],
): {
  graph: GraphData;
  /** The checkbox, given whether the graph has any of them, drawn or left out. */
  control: (held: boolean) => ReactNode;
} {
  const keep = [...centres].sort().join("\n");
  const kept = useMemo(
    () => (include ? { graph: data, hidden: 0 } : withoutViews(data, new Set(keep.split("\n")))),
    [data, include, keep],
  );
  return {
    graph: kept.graph,
    control: (held) => (
      <IncludeToggle
        testId={testId}
        what="views"
        label="provisaGraph.includeViews"
        held={held}
        include={include}
        onChange={setInclude}
        hidden={kept.hidden}
      />
    ),
  };
}
