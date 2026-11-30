// Copyright (c) 2026 Kenneth Stott
// Canary: 5b8d3e62-0a9f-4c17-b4e2-7f1c9a6d3e08
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277 rule 4: the review of a table's latest profile run -- its proposed constraints
// (REQ-1934) or its suggested classifications (REQ-2147) -- holds a task, so each dialog has a deep
// link: `?review=constraints` or `?review=classifications`. The parameter belongs to the open table
// (DETAIL_VIEWS' alsoClears). On a page that shows several tables' profiles (a data product's
// Profile section) `?table=` names the table whose review is open, written on opening and removed
// on closing (`namesTable`), as the profile runs dialog does.

import { useDialogParam } from "../../components/modal/useDialogParam";
import { PROFILE_TABLE_PARAM } from "./useProfileRunsParam";

export const REVIEW_PARAM = "review";
export const REVIEWS = ["constraints", "classifications"] as const;
export type ProfileReview = (typeof REVIEWS)[number];

function isReview(value: string | null): value is ProfileReview {
  return REVIEWS.some((r) => r === value);
}

export interface ProfileReviewParam {
  /** The review the URL opens; null while it names none (a value that is no review opens none). */
  review: ProfileReview | null;
  /** The table the URL names (`?table=`), as an id; null when it names none. */
  tableId: number | null;
  /** Opens a review; with `namesTable`, of the table given. */
  open: (review: ProfileReview, tableId?: number) => void;
  close: () => void;
}

export function useProfileReviewParam(namesTable = false): ProfileReviewParam {
  const dialog = useDialogParam(REVIEW_PARAM);
  const table = useDialogParam(PROFILE_TABLE_PARAM).value;
  return {
    review: isReview(dialog.value) ? dialog.value : null,
    tableId: table === null ? null : Number(table),
    open: (review, tableId) => {
      if (!namesTable) return dialog.open(review);
      if (tableId === undefined) throw new Error("this page's profile review names its table");
      dialog.open(review, { [PROFILE_TABLE_PARAM]: String(tableId) });
    },
    close: () => dialog.close(namesTable ? [PROFILE_TABLE_PARAM] : []),
  };
}
