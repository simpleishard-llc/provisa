// Copyright (c) 2026 Kenneth Stott
// Canary: 2ce84d36-bba9-4de1-ae8b-e7811bed06e7
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277 (amended 2026-12-20, DETAIL TABS SCROLL IN ONE ROW): a detail panel's tabs stay on one
// row that scrolls left to right. jsdom lays nothing out, so the row's geometry is stubbed: each
// tab is 100px wide, the row's viewport `width` px, and the viewport keeps its own scrollLeft.

import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { fireEvent, screen } from "@testing-library/react";
import { Tabs } from "@mantine/core";
import { useState } from "react";
import { renderWithProviders } from "../../../test-utils/render";
import { DetailTabList } from "../DetailTabList";

const TAB = 100;
const geometry = { width: 0 };
const scrolled = new WeakMap<Element, number>();
const VIEWPORT = "detail-tabs__viewport";
const saved: [object, string, PropertyDescriptor | undefined][] = [];

function stub(target: object, name: string, descriptor: PropertyDescriptor) {
  saved.push([target, name, Object.getOwnPropertyDescriptor(target, name)]);
  Object.defineProperty(target, name, { configurable: true, ...descriptor });
}

const tabsIn = (vp: Element) => Array.from(vp.querySelectorAll('[role="tab"]'));
const isViewport = (el: Element) => el.classList.contains(VIEWPORT);

beforeEach(() => {
  stub(HTMLElement.prototype, "clientWidth", {
    get(this: HTMLElement) {
      return isViewport(this) ? geometry.width : 0;
    },
  });
  stub(HTMLElement.prototype, "scrollWidth", {
    get(this: HTMLElement) {
      return isViewport(this) ? tabsIn(this).length * TAB : 0;
    },
  });
  stub(Element.prototype, "scrollLeft", {
    get(this: Element) {
      return scrolled.get(this) ?? 0;
    },
    set(this: Element, v: number) {
      const max = isViewport(this) ? tabsIn(this).length * TAB - geometry.width : 0;
      scrolled.set(this, Math.max(0, Math.min(v, max)));
    },
  });
  stub(Element.prototype, "getBoundingClientRect", {
    value(this: Element) {
      const vp = this.closest(`.${VIEWPORT}`);
      const at = (left: number, width: number) =>
        ({
          left,
          right: left + width,
          width,
          top: 0,
          bottom: 20,
          height: 20,
          x: left,
          y: 0,
        }) as DOMRect;
      if (vp === null) return at(0, 0);
      if (this === vp) return at(0, geometry.width);
      const i = tabsIn(vp).indexOf(this);
      if (i < 0) return at(0, 0);
      return at(i * TAB - (scrolled.get(vp) ?? 0), TAB);
    },
  });
});

afterEach(() => {
  for (const [target, name, d] of saved.reverse()) {
    if (d) Object.defineProperty(target, name, d);
    else delete (target as Record<string, unknown>)[name];
  }
  saved.length = 0;
});

const NAMES = ["identity", "associations", "load", "api", "quality", "columns", "access"];

function Bar({ initial }: { initial: string }) {
  const [value, setValue] = useState(initial);
  return (
    <Tabs value={value} onChange={(v) => v && setValue(v)}>
      <DetailTabList aria-label="sections" data-testid="bar">
        {NAMES.map((n) => (
          <Tabs.Tab key={n} value={n} data-testid={`tab-${n}`}>
            {n}
          </Tabs.Tab>
        ))}
      </DetailTabList>
    </Tabs>
  );
}

const viewport = () => document.querySelector(`.${VIEWPORT}`) as HTMLElement;

describe("DetailTabList", () => {
  it("keeps every tab on one row: the list never wraps", () => {
    geometry.width = 300;
    renderWithProviders(<Bar initial="identity" />);
    const list = screen.getByRole("tablist");
    expect(list.style.flexWrap).toBe("nowrap");
    expect(viewport().contains(list)).toBe(true);
  });

  it("shows no chevron when every tab fits", () => {
    geometry.width = NAMES.length * TAB + 50;
    renderWithProviders(<Bar initial="identity" />);
    expect(screen.queryByTestId("bar-scroll-start")).toBeNull();
    expect(screen.queryByTestId("bar-scroll-end")).toBeNull();
  });

  it("shows a chevron on each side that has hidden tabs, and scrolls by it", () => {
    geometry.width = 300;
    renderWithProviders(<Bar initial="identity" />);
    expect(screen.queryByTestId("bar-scroll-start")).toBeNull();
    expect(screen.getByTestId("bar-scroll-end")).toBeTruthy();
    expect(viewport().dataset.overflowEnd).toBe("true");

    fireEvent.click(screen.getByTestId("bar-scroll-end"));
    expect(viewport().scrollLeft).toBeGreaterThan(0);
    expect(screen.getByTestId("bar-scroll-start")).toBeTruthy();

    viewport().scrollLeft = NAMES.length * TAB;
    fireEvent.scroll(viewport());
    expect(screen.queryByTestId("bar-scroll-end")).toBeNull();
    fireEvent.click(screen.getByTestId("bar-scroll-start"));
    expect(viewport().scrollLeft).toBeLessThan(NAMES.length * TAB - 300);
  });

  it("scrolls the selected tab into view when opened on it (a deep link)", () => {
    geometry.width = 300;
    renderWithProviders(<Bar initial="access" />);
    const vp = viewport();
    const left = 6 * TAB - vp.scrollLeft;
    expect(left).toBeGreaterThanOrEqual(0);
    expect(left + TAB).toBeLessThanOrEqual(300);
  });

  it("scrolls the selected tab into view on selection", () => {
    geometry.width = 300;
    renderWithProviders(<Bar initial="access" />);
    fireEvent.click(screen.getByTestId("tab-identity"));
    expect(viewport().scrollLeft).toBe(0);
  });

  it("scrolls sideways on a shift-wheel", () => {
    geometry.width = 300;
    renderWithProviders(<Bar initial="identity" />);
    fireEvent.wheel(viewport(), { deltaY: 120, deltaX: 0, shiftKey: true });
    expect(viewport().scrollLeft).toBe(120);
  });

  it("leaves arrow keys moving between tabs", () => {
    geometry.width = 300;
    renderWithProviders(<Bar initial="identity" />);
    const first = screen.getByTestId("tab-identity");
    first.focus();
    fireEvent.keyDown(first, { key: "ArrowRight" });
    expect(document.activeElement).toBe(screen.getByTestId("tab-associations"));
  });
});
