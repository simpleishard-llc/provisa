// Copyright (c) 2026 Kenneth Stott
// Canary: aff949cd-fa99-4d74-898c-fbf4f96721d6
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
import { useIncludeViews } from "../provisa-graph/useIncludeViews";
import { withoutViews, type GraphData } from "./graphModel";

export function useWithoutViews(
  data: GraphData,
  centres: Iterable<string>,
  testId: string,
): { graph: GraphData; control: ReactNode } {
  const [include, setInclude] = useIncludeViews();
  const keep = [...centres].sort().join("\n");
  const kept = useMemo(
    () => (include ? { graph: data, hidden: 0 } : withoutViews(data, new Set(keep.split("\n")))),
    [data, include, keep],
  );
  return {
    graph: kept.graph,
    control: (
      <IncludeToggle
        testId={testId}
        what="views"
        label="provisaGraph.includeViews"
        hiddenLabel="provisaGraph.viewsHidden"
        include={include}
        onChange={setInclude}
        hidden={kept.hidden}
      />
    ),
  };
}
