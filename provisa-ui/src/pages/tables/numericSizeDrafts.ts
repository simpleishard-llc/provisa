// Copyright (c) 2026 Kenneth Stott
// Canary: b33deca0-44e3-49cf-a4e6-49f0650f7710
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { useState } from "react";

export interface SizeDraft {
  precision: number | "";
  scale: number | "";
}
export interface HeldSizeDraft {
  held: SizeDraft | undefined;
  hold: (draft: SizeDraft | null) => void;
}

/** The sizes typed in part of a list's columns: the one held for a column, by its name. */
export function useNumericSizeDrafts(): (column: string) => HeldSizeDraft {
  const [drafts, setDrafts] = useState<Record<string, SizeDraft>>({});
  return (column) => ({
    held: drafts[column],
    hold: (draft) =>
      setDrafts((prev) => {
        const next = { ...prev };
        if (draft === null) delete next[column];
        else next[column] = draft;
        return next;
      }),
  });
}
