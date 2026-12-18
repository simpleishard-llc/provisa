// Copyright (c) 2026 SimpleIsHard LLC
// Canary: 6107f192-d0ef-475f-90b7-b03e0f2b6023
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2174 (EVERY LANE NODE INFORMS AND LINKS): a table's facts as the graph reads them, for its
// hover card and detail panel.

import type { Selection } from "../../api/metaGraph";
import type { NodeInfo } from "./graphModel";
import { PASSES_THROUGH, type ViewFacts } from "./tableViews";

/** A table's facts: its source and description, and its checkers' latest scans (its quality);
 * whether it is a view, from its source, and one passing base columns through (tableViews.ts). */
export const TABLE_FACTS: Selection = {
  fields: ["source_id", "description", PASSES_THROUGH],
  rels: {
    checkedBy: { sel: { fields: ["latest_outcome", "latest_run_at"] } },
  },
};

/** A table's facts as TABLE_FACTS reads them. */
export interface TableFacts extends ViewFacts {
  description?: string | null;
  checkedBy?: { latestOutcome: "pass" | "fail" | null; latestRunAt: string | null }[] | null;
}

/** A table's facts, as TABLE_FACTS reads them: its quality is its checkers' worst latest scan. */
export function tableFacts(t: TableFacts): NodeInfo {
  const runs = t.checkedBy ?? [];
  const outcomes = runs.map((r) => r.latestOutcome);
  const at = runs.map((r) => r.latestRunAt).filter((x): x is string => x !== null);
  return {
    source: t.sourceId ?? undefined,
    description: t.description ?? undefined,
    quality:
      runs.length === 0
        ? undefined
        : outcomes.includes("fail")
          ? "fail"
          : outcomes.includes("pass")
            ? "pass"
            : "none",
    checkedAt: at.length === 0 ? undefined : at.sort().at(-1),
  };
}
