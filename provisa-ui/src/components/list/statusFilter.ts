// Copyright (c) 2026 Kenneth Stott
// Canary: 2c7e5a91-0f4d-4b8e-9a63-d1e8b7f40c25
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277 rule 12: the count strip's status filter (CountStrip), held in the URL and applied to the
// list as one of its narrowings.

import type { TFunction } from "i18next";
import { filterNarrowing, type Narrowing } from "./leftOut";
import { useUrlFilter } from "./useUrlFilter";

/** The status filter of a list page, held in the URL under `param`. */
export function useStatusFilter(param = "status"): [string, (status: string) => void] {
  return useUrlFilter(param);
}

/** The status filter as a narrowing of the list; null while no status is selected. */
export function statusNarrowing<T>(
  t: TFunction,
  active: string,
  statusOf: (item: T) => string,
  clear: () => void,
): Narrowing<T> | null {
  return filterNarrowing<T>(
    t,
    active !== "",
    t("countStrip.status"),
    (item) => statusOf(item) === active,
    clear,
  );
}
