// Copyright (c) 2026 Kenneth Stott
// Canary: 35e193a1-2287-4d89-aa99-823668aac60b
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277 rule 16: the one button of a list a filter emptied undoes that filter.

import type { TFunction } from "i18next";
import type { EmptyStateAction } from "./EmptyState";
import type { Narrowing } from "./leftOut";

/**
 * The action of a list that `narrowings` emptied though the page holds `items`: it undoes each
 * narrowing that leaves out the first item, so the list shows rows again. Labelled as that narrowing's
 * own action when there is one. Asked of a list no narrowing emptied, it throws: such a list is
 * empty because the page holds nothing, and its empty state offers to add instead.
 */
export function undoNarrowingAction<T>(
  t: TFunction,
  items: readonly T[],
  narrowings: readonly (Narrowing<T> | null)[],
): EmptyStateAction {
  if (items.length === 0) {
    throw new Error(
      "undoNarrowingAction: the page holds no item, so no narrowing emptied the list",
    );
  }
  const first = items[0];
  const hiding = narrowings.filter((n): n is Narrowing<T> => n !== null && n.hides(first));
  if (hiding.length === 0) {
    throw new Error("undoNarrowingAction: no narrowing leaves out the items the page holds");
  }
  return {
    label: hiding.length === 1 ? hiding[0].action(first) : t("emptyState.undoNarrowing"),
    onClick: () => {
      for (const n of hiding) n.bringIn(first);
    },
  };
}
