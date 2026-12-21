// Copyright (c) 2026 SimpleIsHard LLC
// Canary: dc1fbc55-9782-4ab9-bb6d-5f3cc4c061cc
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2281 (amended 2026-12-20, THE MDM ADAPTER IS BACK IN SCOPE, THE WIZARD STAYS DEFERRED): a
// cross-reference adapter as the edit form holds it, and as an edit sends it: a held adapter
// unchanged, an added one by its addresses.

import type {
  EntityCrosswalk,
  EntityCrosswalkInput,
  EntityCrosswalkNew,
  EntityCrosswalkStored,
} from "../../api/entities";

/** An adapter the form holds: one the entity holds, or one added in this edit. */
export type CrosswalkDraft = EntityCrosswalk | ({ added: true } & EntityCrosswalkNew);

export const isAddedCrosswalk = (
  d: CrosswalkDraft,
): d is Extract<CrosswalkDraft, { added: true }> => "added" in d;

/** A held adapter is sent back as stored; an added one by its addresses. */
export function crosswalkInput(draft: CrosswalkDraft): EntityCrosswalkInput {
  if (isAddedCrosswalk(draft)) {
    const { added: _added, ...named } = draft;
    return named;
  }
  const stored: EntityCrosswalkStored = {
    table_id: draft.table_id,
    golden_column: draft.golden_column,
    system_column: draft.system_column,
    source_table_column: draft.source_table_column,
    key_column: draft.key_column,
    mappings: draft.mappings.map((m) => ({
      system: m.system,
      source_table: m.source_table,
      table_id: m.table_id,
      separator: m.separator,
      columns: [...m.columns],
    })),
  };
  return stored;
}

/** An adapter's addresses, as its label shows them. */
export interface CrosswalkPlace {
  table: string;
  golden: string;
  system: string;
  key: string;
  mappings: { system: string; sourceTable: string | null; table: string }[];
}

function placeOf(named: {
  table: string;
  golden_column: string;
  system_column: string;
  key_column: string;
  mappings: { system: string; source_table: string | null; table: string }[];
}): CrosswalkPlace {
  return {
    table: named.table,
    golden: named.golden_column,
    system: named.system_column,
    key: named.key_column,
    mappings: named.mappings.map((m) => ({
      system: m.system,
      sourceTable: m.source_table,
      table: m.table,
    })),
  };
}

/** An adapter's addresses; null for one in a domain the reader cannot read. */
export function crosswalkPlace(d: CrosswalkDraft): CrosswalkPlace | null {
  if (isAddedCrosswalk(d)) return placeOf(d);
  if (d.hidden) return null;
  return placeOf(d);
}
