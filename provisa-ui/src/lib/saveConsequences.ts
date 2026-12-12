// Copyright (c) 2026 Kenneth Stott
// Canary: 17eb8372-8606-4946-9009-7a82e3224b93
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import type { ColumnDependentsResult, MutationResult } from "../types/admin";
import type { Dependent } from "./dependents";

/** REQ-1969: what a save the server has not made yet would do, and the answer that confirms it. */
export interface SaveConsequences {
  affected: ColumnDependentsResult[];
  confirmation: string;
}

/** The consequences a save was answered with, or null when the answer asks for no confirmation. */
export function consequencesOf(result: MutationResult): SaveConsequences | null {
  if (result.code !== "schema.save_needs_confirmation") return null;
  const { columns, confirmation } = result.params as {
    columns: Record<string, (Dependent & { outcome: string })[]>;
    confirmation: string;
  };
  return {
    affected: Object.entries(columns).map(([columnName, found]) => ({
      columnName,
      dependents: found.map((d) => ({
        kind: d.kind,
        name: d.label || d.name,
        detail: d.outcome,
        breaksOn: "remove",
      })),
    })),
    confirmation,
  };
}

/** What the advisory check (REQ-1484) warns of beyond what the save itself will ask: the server
 *  lists the relationships a dropped column is keyed on and waits for their confirmation, so they
 *  are not asked about twice. */
export function advisoryOnly(found: ColumnDependentsResult[]): ColumnDependentsResult[] {
  return found
    .map((c) => ({ ...c, dependents: c.dependents.filter((d) => d.kind !== "relationship") }))
    .filter((c) => c.dependents.length > 0);
}
