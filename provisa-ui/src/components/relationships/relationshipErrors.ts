// Copyright (c) 2026 Kenneth Stott
// Canary: b3b7f411-9e19-4e31-8324-c245aa00a937
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import type { ListedTable } from "../../types/admin";
import { missingSizes } from "./keySizes";
import { keyColumns, unpairedKeys, type RelForm } from "./relationship-types";
import type { RelationshipSection } from "./relationshipSections";

/** A field of the edit form that Save would refuse, as far as the form itself can tell. */
export type RefusedField =
  | "sourceTable"
  | "sourceColumn"
  | "targetTable"
  | "targetColumn"
  | "targetFunction"
  | "keysUnpaired"
  | "viaSourceColumn"
  | "viaTargetColumn"
  | "relationKind"
  | "sameEntityDirect"
  | "sameEntityCardinality";

/** What Save would refuse of ``form``: the server's own rules (save_relationship), where they rest
 *  on nothing but what the form holds. */
export function refusedFields(form: RelForm): ReadonlySet<RefusedField> {
  const refused = new Set<RefusedField>();
  const toTable = form.targetType === "table";
  if (!form.sourceTableId) refused.add("sourceTable");
  if (!form.sourceColumn) refused.add("sourceColumn");
  if (toTable) {
    if (!form.targetTableId) refused.add("targetTable");
    if (!form.targetColumn) refused.add("targetColumn");
  } else if (!form.targetFunctionName) refused.add("targetFunction");
  if (unpairedKeys(form) !== null) refused.add("keysUnpaired");
  // REQ-1586: each end of a junction pairs with the relationship's own key there.
  if (toTable && form.viaTable) {
    const count = (stored: string) => keyColumns(stored).length;
    if (count(form.viaSourceColumn) !== count(form.sourceColumn)) refused.add("viaSourceColumn");
    if (count(form.viaTargetColumn) !== count(form.targetColumn)) refused.add("viaTargetColumn");
  }
  // REQ-2371: a one-to-one has no one side to be the parent. A function's is saved one-to-many.
  const oneToOne = toTable && form.cardinality === "one-to-one";
  if (form.relationKind === "hierarchical" && oneToOne) refused.add("relationKind");
  // REQ-2141: the same entity is one row to one row, joined directly.
  if (form.sameEntity) {
    if (!toTable || form.viaTable) refused.add("sameEntityDirect");
    else if (!oneToOne) refused.add("sameEntityCardinality");
  }
  return refused;
}

const SECTION_OF: Record<RefusedField, RelationshipSection> = {
  sourceTable: "join",
  sourceColumn: "join",
  targetTable: "join",
  targetColumn: "join",
  targetFunction: "join",
  keysUnpaired: "join",
  viaSourceColumn: "join",
  viaTargetColumn: "join",
  relationKind: "meaning",
  sameEntityDirect: "meaning",
  sameEntityCardinality: "meaning",
};

/** How many fields of each section Save would refuse; a key column with no size is one (REQ-826). */
export function sectionErrors(
  form: RelForm,
  tables: ListedTable[],
): Partial<Record<RelationshipSection, number>> {
  const counts: Record<RelationshipSection, number> = {
    overview: 0,
    join: 0,
    names: 0,
    meaning: 0,
  };
  for (const field of refusedFields(form)) counts[SECTION_OF[field]] += 1;
  counts.join += missingSizes(form, tables);
  return counts;
}
