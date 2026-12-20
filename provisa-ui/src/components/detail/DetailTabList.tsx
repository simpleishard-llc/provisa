// Copyright (c) 2026 Kenneth Stott
// Canary: 12339cd0-cb60-4f1e-b52d-07d0b1fe3c71
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277 (amended 2026-12-20, DETAIL TABS SCROLL IN ONE ROW): the one tab bar of every detail
// panel. Its tabs never wrap: they stay on one row that scrolls left to right. An edge with hidden
// tabs fades and shows a small chevron that scrolls the row; a trackpad and a shift-wheel scroll it;
// arrow keys move between tabs as Mantine's Tabs.List does. The selected tab is scrolled into view
// when the bar opens (a deep link to a tab included) and whenever another tab is selected.
// Drawn inside a Mantine <Tabs>, in place of <Tabs.List>, with the same props.

import { useLayoutEffect, useRef, useState } from "react";
import { ActionIcon, Box, Tabs, type TabsListProps } from "@mantine/core";
import { ChevronLeft, ChevronRight } from "lucide-react";
import { useTranslation } from "react-i18next";

/** How far a chevron scrolls the row: most of what is in view, so one tab stays for context. */
const PAGE = 0.8;

/** +1 where the row's start is on the left, -1 where it is on the right (a right-to-left language),
 * whose scrollLeft runs from 0 at the start to negative at the end. */
const forward = (vp: HTMLElement): 1 | -1 => (getComputedStyle(vp).direction === "rtl" ? -1 : 1);

export function DetailTabList({
  "data-testid": testId,
  style,
  mt,
  mb,
  ...props
}: TabsListProps & { "data-testid"?: string }) {
  const { t } = useTranslation();
  const viewportRef = useRef<HTMLDivElement>(null);
  const [edges, setEdges] = useState({ start: false, end: false });
  const lastSelected = useRef<string | null>(null);

  const measure = () => {
    const vp = viewportRef.current;
    if (vp === null) return;
    const offset = Math.abs(vp.scrollLeft);
    const start = offset > 0;
    const end = Math.ceil(offset + vp.clientWidth) < vp.scrollWidth;
    setEdges((prev) => (prev.start === start && prev.end === end ? prev : { start, end }));
  };

  // After every render: bring a newly selected tab into view (on open, on a deep link, on
  // selection), then read which edges hide tabs. A render that keeps the same tab selected leaves
  // the row where the reader scrolled it.
  useLayoutEffect(() => {
    const vp = viewportRef.current;
    if (vp === null) return;
    const selected = vp.querySelector<HTMLElement>('[role="tab"][aria-selected="true"]');
    const key = selected?.id ?? null;
    if (selected !== null && key !== lastSelected.current) {
      lastSelected.current = key;
      const box = vp.getBoundingClientRect();
      const tab = selected.getBoundingClientRect();
      if (tab.left < box.left) vp.scrollLeft += tab.left - box.left;
      else if (tab.right > box.right) vp.scrollLeft += tab.right - box.right;
    }
    measure();
  });

  // The row's width changes with the panel's, so its edges are read again. A vertical wheel with
  // shift held scrolls the row sideways; a trackpad's sideways swipe (deltaX) scrolls it natively and
  // is left alone. The wheel is listened to directly, not through React, whose wheel listener is
  // passive and so cannot keep the page from scrolling too.
  useLayoutEffect(() => {
    const vp = viewportRef.current;
    if (vp === null) return;
    const observer = new ResizeObserver(measure);
    observer.observe(vp);
    const onWheel = (e: WheelEvent) => {
      if (!e.shiftKey || e.deltaX !== 0 || e.deltaY === 0) return;
      e.preventDefault();
      vp.scrollLeft += forward(vp) * e.deltaY;
      measure();
    };
    vp.addEventListener("wheel", onWheel, { passive: false });
    return () => {
      observer.disconnect();
      vp.removeEventListener("wheel", onWheel);
    };
  }, []);

  const scrollBy = (direction: 1 | -1) => {
    const vp = viewportRef.current;
    if (vp === null) return;
    vp.scrollLeft += forward(vp) * direction * Math.max(1, Math.round(vp.clientWidth * PAGE));
    measure();
  };

  const chevron = (side: "start" | "end") => (
    <ActionIcon
      variant="subtle"
      color="gray"
      size="sm"
      className={`detail-tabs__chevron detail-tabs__chevron--${side}`}
      aria-label={t(side === "start" ? "detailTabs.scrollStart" : "detailTabs.scrollEnd")}
      tabIndex={-1}
      onClick={() => scrollBy(side === "start" ? -1 : 1)}
      data-testid={testId === undefined ? undefined : `${testId}-scroll-${side}`}
    >
      {side === "start" ? <ChevronLeft size={14} /> : <ChevronRight size={14} />}
    </ActionIcon>
  );

  return (
    // The bar's margins stand on the row: inside the scrolling viewport they would scroll with it.
    <Box
      className="detail-tabs"
      mt={mt}
      mb={mb}
      data-testid={testId === undefined ? undefined : `${testId}-row`}
    >
      {edges.start && chevron("start")}
      <div
        ref={viewportRef}
        className="detail-tabs__viewport"
        data-overflow-start={edges.start}
        data-overflow-end={edges.end}
        onScroll={measure}
      >
        <Tabs.List {...props} data-testid={testId} style={[style, { flexWrap: "nowrap" }]} />
      </div>
      {edges.end && chevron("end")}
    </Box>
  );
}
