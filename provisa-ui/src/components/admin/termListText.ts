// Copyright (c) 2026 Kenneth Stott
// Canary: 5b43bc50-dd44-4f37-9cff-878ad606e5c7
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277 (amended 2026-12-23): what the Ontology page's term list says of each term in its
// columns, for the row, its sort and the page's search.

import type { TFunction } from "i18next";
import type { GroundedTo, ListedGlossaryTerm } from "../../api/glossary";
import { servedColumnName, servedTableName } from "../../lib/servedNames";

/** The first line of a term's definition; nothing where it has none. */
export function definitionLine(term: Pick<ListedGlossaryTerm, "definition">): string {
  return (term.definition ?? "").trim().split("\n", 1)[0];
}

/** A table's or column's name as SQL serves it. */
export const groundedName = (to: GroundedTo): string =>
  to.column_name === null
    ? servedTableName(to)
    : `${servedTableName(to)}.${servedColumnName({ ...to, column_name: to.column_name })}`;

/** The table or column a term is grounded to, by the name SQL serves it; a term with none of its
 * own says how it stands: grounded through other terms, through a draft, or not grounded. */
export function groundedLabel(
  term: Pick<ListedGlossaryTerm, "grounded_to" | "grounding">,
  t: TFunction,
): string {
  return term.grounded_to === null
    ? t(`glossaryTab.groundingValue_${term.grounding}`)
    : groundedName(term.grounded_to);
}

/** How many more tables and columns a term is grounded to than the one its row names; "" for none. */
export function moreGrounded(term: ListedGlossaryTerm): string {
  const more = term.grounded_to === null ? 0 : term.table_count + term.ref_count - 1;
  return more > 0 ? `+${more}` : "";
}

/** Every text a term's row shows, and its whole definition: what the page's search reads. */
export function termTexts(term: ListedGlossaryTerm, t: TFunction): (string | null)[] {
  return [
    term.name,
    term.definition,
    t(`glossaryTab.status_${term.status}`),
    groundedLabel(term, t),
    term.grounded_to === null ? null : t(`glossaryTab.groundingEdge_${term.grounded_to.edge_kind}`),
    moreGrounded(term),
    String(term.relationships),
  ];
}
