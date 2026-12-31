// Copyright (c) 2026 Kenneth Stott
// Canary: 043c14e1-29b9-4fc9-9ec0-bba77bc679df
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { useState } from "react";

/**
 * REQ-2366: a relationship's detail, in four sections: the same tabs in its read view and its edit
 * form, for every relationship.
 */
export type RelationshipSection = "overview" | "join" | "names" | "meaning";
export const RELATIONSHIP_SECTIONS: RelationshipSection[] = [
  "overview",
  "join",
  "names",
  "meaning",
];

/** The section the address names; one it does not know is the first. */
export function relationshipSectionOf(tab: string | null): RelationshipSection {
  return RELATIONSHIP_SECTIONS.find((s) => s === tab) ?? "overview";
}

/**
 * The section in view. The page keeps it in the address (`value` and `onChange`); without them the
 * detail keeps its own, starting on Overview.
 */
export function useRelationshipSection(
  value?: RelationshipSection,
  onChange?: (section: RelationshipSection) => void,
) {
  const [own, setOwn] = useState<RelationshipSection>("overview");
  return value !== undefined && onChange !== undefined
    ? ([value, onChange] as const)
    : ([own, setOwn] as const);
}
