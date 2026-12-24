// Copyright (c) 2026 Kenneth Stott
// Canary: a7e4b0d3-2c96-4f18-b35d-60c1f98e7a42
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1443 (amended 2026-12-23): the derived tags of the Tables and Views lists. The server computes
// each table's (`derivedTags`); here is how they are named, and the list's filter by them, held in the
// URL (`?tag=`): one tag, or every table but the views Provisa generated.

import type { TFunction } from "i18next";
import { filterNarrowing, type Narrowing } from "../../components/list/leftOut";
import type { RegisteredTable } from "../../types/admin";

/** The derived tags in the order the filter offers them. */
export const DERIVED_TAGS = [
  "fact",
  "dimension",
  "data_quality",
  "entity_links",
  "library",
  "parameterized",
] as const;

/** The tag of a table a read must give a parameter (amended 2026-12-24). */
export const PARAMETERIZED_TAG = "parameterized";

/** The tags of the views Provisa generates for a domain. */
export const GENERATED_TAGS = ["entity_links", "library"] as const;

/** The filter's value that leaves the generated views out. */
export const NOT_GENERATED = "not_generated";

/** The filter's parameter in the URL. */
export const TAG_PARAM = "tag";

type Tagged = Pick<RegisteredTable, "derivedTags">;

/** The tags saying Provisa generated the table. */
export const generatedTagsOf = (table: Tagged) =>
  GENERATED_TAGS.filter((tag) => table.derivedTags.includes(tag));

/** Whether the server tagged the table as one a read must give a parameter. */
export const requiresParameters = (table: Tagged) => table.derivedTags.includes(PARAMETERIZED_TAG);

/** Whether the filter's `value` keeps the table. */
function keeps(value: string, table: Tagged): boolean {
  return value === NOT_GENERATED
    ? generatedTagsOf(table).length === 0
    : table.derivedTags.includes(value);
}

/** The filter's choices over `tables`: the tags one of them carries, and Not generated where one was
 *  generated. The choice in force is always offered, so it can be seen and cleared. */
export function tagChoices(tables: readonly Tagged[], active: string): string[] {
  const generated = tables.some((table) => generatedTagsOf(table).length > 0);
  return [
    ...DERIVED_TAGS.filter(
      (tag) => tag === active || tables.some((table) => table.derivedTags.includes(tag)),
    ),
    ...(generated || active === NOT_GENERATED ? [NOT_GENERATED] : []),
  ];
}

/** The filter as a narrowing of the list; null while no tag is chosen. */
export function tagNarrowing<T extends Tagged>(
  t: TFunction,
  active: string,
  clear: () => void,
): Narrowing<T> | null {
  return filterNarrowing<T>(
    t,
    active !== "",
    t("tablesPage.tagFilter"),
    (table) => keeps(active, table),
    clear,
  );
}
