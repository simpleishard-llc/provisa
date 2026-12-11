// Copyright (c) 2026 Kenneth Stott
// Canary: b3e7a1d4-6c92-4f08-a5d1-9e2c7b4f1a63
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2371 (LOOKUP DRAWS DOTTED): how the 2D graph draws a relationship type's line when the user
// has set nothing on it. A lookup relationship is dotted; identity, hierarchical and related are
// solid. A style or width the user set on the type wins.

import type { Relationship } from "../../types/admin";
import type { RelLineOverride } from "./graph-model";

/** The Cypher types of the lookup relationships: the edge types drawn dotted. */
export function lookupRelTypes(relationships: Relationship[]): Set<string> {
  const types = new Set<string>();
  for (const r of relationships) {
    if (r.relationKind === "lookup" && r.cypherType !== null) types.add(r.cypherType);
  }
  return types;
}

/** The line style an edge type is drawn in with nothing set on it. */
export const defaultLineStyle = (
  type: string,
  lookups: ReadonlySet<string>,
): RelLineOverride["style"] => (lookups.has(type) ? "dotted" : "solid");

/** A relationship type's line: what the user set, else the default for its kind. */
export function relLine(
  type: string,
  overrides: Record<string, RelLineOverride>,
  lookups: ReadonlySet<string>,
): RelLineOverride {
  return overrides[type] ?? { width: 1.5, style: defaultLineStyle(type, lookups) };
}
