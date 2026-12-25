// Copyright (c) 2026 Kenneth Stott
// Canary: 9244fdfa-5610-411d-931d-7754ae31be01
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2174 (amended 2026-12-05, PARAMETERIZED TABLES IN GRAPHS): the ontology and product graphs
// leave the parameterized tables they read out, with their columns, unless the viewer includes
// them; the node the graph is centred on is always drawn. The checkbox, with how many tables it
// left out, goes beside the hop control.

import { useMemo, type ReactNode } from "react";
import { ParameterizedToggle } from "../provisa-graph/ParameterizedToggle";
import { withoutParameterized, type GraphData } from "./graphModel";

export function useWithoutParameterized(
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
    () =>
      include ? { graph: data, hidden: 0 } : withoutParameterized(data, new Set(keep.split("\n"))),
    [data, include, keep],
  );
  return {
    graph: kept.graph,
    control: (held) => (
      <ParameterizedToggle
        testId={testId}
        held={held}
        include={include}
        onChange={setInclude}
        hidden={kept.hidden}
      />
    ),
  };
}
