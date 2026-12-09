// Copyright (c) 2026 SimpleIsHard LLC
// Canary: 093b6ae4-1058-4d1d-a5f5-ddb4f3f04ac0
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2281 (amended 2026-12-08, ALIAS LISTS FROM A PAIR OF COLUMNS): an alias list as the edit
// form holds it, and as an edit sends it: a held list unchanged, an added one by its addresses.

import type {
  EntityAlias,
  EntityAliasList,
  EntityAliasListInput,
  EntityAliasListStored,
} from "../../api/entities";

/** A list the form holds: one the entity holds, or one added in this edit by its addresses. */
export type AliasListDraft =
  | EntityAliasList
  | { added: true; canonical: string; alias: string; score: string | null; cutoff: number | null };

export const isAdded = (d: AliasListDraft): d is Extract<AliasListDraft, { added: true }> =>
  "added" in d;

/** A held list is sent back as stored; an added one by its addresses. */
export function aliasListInput(draft: AliasListDraft): EntityAliasListInput {
  if (isAdded(draft)) {
    const { canonical, alias, score, cutoff } = draft;
    return { canonical, alias, score, cutoff };
  }
  const stored: EntityAliasListStored = {
    table_id: draft.table_id,
    canonical_column: draft.canonical_column,
    alias_column: draft.alias_column,
    score_column: draft.score_column,
    cutoff: draft.cutoff,
  };
  return stored;
}

// REQ-2281 (amended 2026-12-09, ONE ALIASES SECTION): the typed entries an edit drafts beside
// its alias tables.

const sameEntry = (a: EntityAlias, b: EntityAlias) =>
  a.alias === b.alias &&
  a.negative === b.negative &&
  a.canonical === b.canonical &&
  a.reason === b.reason;

/** A typed entry as an edit adds it. */
export type TypedAliasInput =
  { alias: string; canonical: string } | { alias: string; negative: true; reason: string };

/** An added entry as sent. The adder fills the name it matches as, or the reason it never does. */
function inputOf(a: EntityAlias): TypedAliasInput {
  if (a.negative) {
    if (a.reason === null) throw new Error(`${a.alias}: a negative entry has no reason`);
    return { alias: a.alias, negative: true, reason: a.reason };
  }
  if (a.canonical === null) throw new Error(`${a.alias}: an alias matches as no name`);
  return { alias: a.alias, canonical: a.canonical };
}

/** The typed entries an edit changes: those to remove (held, not kept as they were) and those to
 *  add (drafted, not held as they are). A changed entry is removed, then added. */
export function typedAliasChanges(
  held: EntityAlias[],
  drafted: EntityAlias[],
): { removed: string[]; added: TypedAliasInput[] } {
  return {
    removed: held.filter((h) => !drafted.some((d) => sameEntry(d, h))).map((h) => h.alias),
    added: drafted.filter((d) => !held.some((h) => sameEntry(h, d))).map(inputOf),
  };
}
