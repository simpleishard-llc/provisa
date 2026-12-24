// Copyright (c) 2026 Kenneth Stott
// Canary: 3cb80583-96d2-4666-a434-f6eaba62e9b4
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277 (amended 2026-12-23): the Ontology page's list draws its columns with no term open and
// its names alone beside one, so its rows change height as a term opens and closes. The row opened
// stays in sight, and closing finds the full list scrolled where it was left.

import { useCallback, useLayoutEffect, useRef, type MouseEvent } from "react";

export function useListPlace(open: boolean, page: number) {
  const place = useRef<{ list: HTMLElement; page: number; top: number } | null>(null);
  const wasOpen = useRef(open);

  /** On a click on a row, before it opens: where the full list stands. */
  const keep = useCallback(
    (e: MouseEvent<HTMLElement>) => {
      const list = e.currentTarget.closest<HTMLElement>(".table-scroll");
      if (!open && list !== null) place.current = { list, page, top: list.scrollTop };
    },
    [open, page],
  );

  useLayoutEffect(() => {
    if (wasOpen.current === open) return;
    wasOpen.current = open;
    const at = place.current;
    if (at === null) return;
    if (open) {
      at.list.querySelector(".row-selected")?.scrollIntoView({ block: "nearest" });
      return;
    }
    // A page turned beside the open term is where the reader is now.
    if (at.page === page) at.list.scrollTop = at.top;
    place.current = null;
  }, [open, page]);

  return { keep };
}
