// Copyright (c) 2026 Kenneth Stott
// Canary: 4a29d2a6-f7ec-4942-836c-074e5bd3971d
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277 (maintainer 2026-12-20): the Ontology page's term list, the column at the left of the
// term detail. Its right edge is the splitter every resizable pane uses (SplitHandle): dragged or
// moved with the arrow keys, its width kept per browser (useResizableSize).

import type { ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { useResizableSize } from "../../hooks/useResizableSize";
import { SplitHandle } from "../list/SplitHandle";
import {
  TERM_DETAIL_MIN,
  TERM_LIST_MAX,
  TERM_LIST_MIN,
  TERM_LIST_WIDTH,
  TERM_LIST_WIDTH_KEY,
} from "./termListWidth";

export function TermListColumn({ children }: { children: ReactNode }) {
  const { t } = useTranslation();
  const { ref, size, startResize, onHandleKeyDown } = useResizableSize<HTMLDivElement>(
    TERM_LIST_WIDTH_KEY,
    {
      initial: TERM_LIST_WIDTH,
      min: TERM_LIST_MIN,
      // Asked for only while the handle is dragged or moved, so the column is in its row.
      max: (): number => {
        const row: HTMLElement | null | undefined = ref.current?.parentElement;
        if (!row) throw new Error("the term list is resized while it is not in its row");
        return Math.min(TERM_LIST_MAX, row.clientWidth - TERM_DETAIL_MIN);
      },
      edge: "right",
    },
  );
  return (
    <>
      <div
        ref={ref}
        style={{
          width: size,
          // A width kept in a wider window yields to the least the rest of the row keeps; the
          // list's least wins over that.
          minWidth: TERM_LIST_MIN,
          maxWidth: `calc(100% - ${TERM_DETAIL_MIN}px)`,
          flexShrink: 0,
          display: "flex",
          flexDirection: "column",
        }}
        data-testid="glossary-list"
      >
        {children}
      </div>
      <SplitHandle
        orientation="vertical"
        label={t("explore.resizeSide")}
        onPointerDown={startResize}
        onKeyDown={onHandleKeyDown}
        testId="glossary-list-handle"
      />
    </>
  );
}
