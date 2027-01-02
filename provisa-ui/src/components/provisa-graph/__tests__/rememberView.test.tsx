// Copyright (c) 2026 Kenneth Stott
// Canary: 12991318-2c19-48da-ad43-bcc479ce424b
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2239: a page's diagram opens whole, as the fit control shows it, and comes back in the view
// its reader left it in. Any other graph opens as before.
// The real cytoscape, headless, with a canvas of a given size.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen } from "../../../test-utils/render";
import type { CyInstance } from "../../graph/cytoscape-types";
import type { GraphSpec } from "../model";

const held = vi.hoisted(() => ({ cy: null as unknown, width: 1600, height: 900 }));
vi.mock("cytoscape", async (importOriginal) => {
  type Real = ((...a: unknown[]) => unknown) & { use: (e: unknown) => void };
  const real = (await importOriginal<{ default: Real }>()).default;
  const make = (...args: unknown[]) => {
    if (typeof args[0] === "string") return real(...args);
    const o = args[0] as Record<string, unknown>;
    const box = o.container as HTMLElement;
    Object.defineProperty(box, "clientWidth", { get: () => held.width });
    Object.defineProperty(box, "clientHeight", { get: () => held.height });
    const cy = real({ ...o, container: undefined, headless: true, styleEnabled: true });
    // Cytoscape's own fit reads its size, which headless is 1 by 1.
    Object.assign(cy as object, {
      container: () => box,
      width: () => held.width,
      height: () => held.height,
    });
    held.cy = cy;
    return cy;
  };
  return { default: Object.assign(make, { use: real.use.bind(real) }) };
});

import { MARK } from "../stylesheet";
import { ProvisaGraph, type ProvisaGraphProps } from "../ProvisaGraph";

const LANES = {
  lanes: [
    { id: "columns", title: "Columns" },
    { id: "tables", title: "Tables" },
    { id: "terms", title: "Terms" },
  ],
};
const graphOf = (tables: number): GraphSpec => ({
  nodes: [
    { id: "a", type: "term", name: "Shelter", lane: "terms" },
    ...Array.from({ length: tables }, (_, i) => ({
      id: `t${i}`,
      type: "table" as const,
      name: `table ${i}`,
      lane: "tables",
    })),
  ],
  edges: [{ id: "at", source: "a", target: "t0" }],
});
const SMALL = graphOf(1);
const OTHER = graphOf(3);
const BIG = graphOf(60);

const page = (props: Partial<ProvisaGraphProps> = {}) => (
  <ProvisaGraph
    graph={SMALL}
    preset="lanes"
    lanes={LANES}
    testId="g"
    exportName="g"
    remember="page"
    {...props}
  />
);
const drawn = () =>
  vi.waitFor(() => expect(screen.queryByTestId("g-laying-out")).not.toBeInTheDocument());
const cy = () => held.cy as CyInstance;
const view = () => {
  const zoom = cy().zoom();
  const pan = cy().pan();
  return {
    zoom,
    x: (held.width / 2 - pan.x) / zoom,
    y: (held.height / 2 - pan.y) / zoom,
  };
};
const expectView = (was: ReturnType<typeof view>) => {
  expect(view().zoom).toBeCloseTo(was.zoom, 6);
  expect(view().x).toBeCloseTo(was.x, 4);
  expect(view().y).toBeCloseTo(was.y, 4);
};
/** Opens the page, and answers how it opened and how to leave it. */
const open = async (props: Partial<ProvisaGraphProps> = {}) => {
  const shown = render(page(props));
  await drawn();
  return { ...shown, opened: view() };
};
const press = (control: string) => fireEvent.click(screen.getByTestId(`g-${control}`));

beforeEach(() => {
  held.width = 1600;
  held.height = 900;
  vi.stubGlobal(
    "ResizeObserver",
    class {
      observe() {}
      disconnect() {}
    },
  );
});
afterEach(() => vi.unstubAllGlobals());

describe("a page's diagram", () => {
  it("opens as the fit control shows it, a small one larger than natural size", async () => {
    const { opened } = await open();
    expect(opened.zoom).toBeGreaterThan(1);
    press("fit-all");
    expect(opened.zoom).toBeCloseTo(view().zoom, 1);
  });

  it("opens whole when that is under the readable zoom", async () => {
    const { opened } = await open({ graph: BIG });
    expect(opened.zoom).toBeLessThan(0.6);
  });

  it("comes back in the view it was left in, on a canvas of another size too", async () => {
    const { unmount } = await open({ graph: BIG });
    press("zoom-in");
    press("zoom-in");
    const left = view();
    unmount();
    const again = await open({ graph: BIG });
    expectView(left);
    again.unmount();
    held.width = 1100;
    await open({ graph: BIG });
    expectView(left);
  });

  it("comes back to the same node when the drawing stands elsewhere", async () => {
    const { unmount } = await open({ graph: BIG });
    press("zoom-in");
    press("zoom-in");
    const offset = () => {
      const n = cy().getElementById("t30").renderedBoundingBox({});
      return { x: n.x1 - held.width / 2, y: n.y1 - held.height / 2 };
    };
    const left = offset();
    unmount();
    const key = Object.keys(localStorage).find((k) => k.includes("graph.view."))!;
    const kept = JSON.parse(localStorage.getItem(key)!) as { view: { at: { near: string } } };
    expect(cy().getElementById(kept.view.at.near).empty()).toBe(false);
    held.width = 1100;
    await open({ graph: BIG });
    expect(offset().x).toBeCloseTo(left.x, 3);
    expect(offset().y).toBeCloseTo(left.y, 3);
  });

  it("left as it opened, is fitted to the canvas it comes back to", async () => {
    const { unmount, opened } = await open({ graph: BIG });
    unmount();
    held.height = 450;
    const again = await open({ graph: BIG });
    expect(again.opened.zoom).toBeLessThan(opened.zoom);
  });

  it("with something else drawn opens whole, and the view left is still there after it", async () => {
    const { unmount, opened } = await open();
    press("zoom-out");
    const left = view();
    unmount();
    const other = await open({ graph: OTHER });
    expect(other.opened.zoom).toBeGreaterThan(1);
    other.unmount();
    await open();
    expectView(left);
    expect(left.zoom).not.toBeCloseTo(opened.zoom, 3);
  });

  it("fitted again by the reader, comes back whole", async () => {
    const { unmount, opened } = await open();
    press("zoom-out");
    press("fit-all");
    unmount();
    await open();
    expect(view().zoom).toBeCloseTo(opened.zoom, 6);
  });

  it("after Reset view is whole, drawn again or not, and comes back whole", async () => {
    const { rerender, unmount, opened } = await open();
    press("zoom-out");
    // The Ontology page's Reset view folds its tables too, which draws the graph again.
    rerender(page({ graph: { ...SMALL }, command: { kind: "reset" } }));
    await drawn();
    await vi.waitFor(() => expect(view().zoom).toBeCloseTo(opened.zoom, 6));
    unmount();
    await open();
    expect(view().zoom).toBeCloseTo(opened.zoom, 6);
  });

  it("is not moved off the view it was left in by the item whose detail is open", async () => {
    const { unmount } = await open({ graph: BIG, focused: ["t3"] });
    press("zoom-out");
    const left = view();
    unmount();
    // The page reopens the item it remembers, after the diagram is drawn.
    const again = await open({ graph: BIG, focused: [] });
    again.rerender(page({ graph: BIG, focused: ["t3"] }));
    expectView(left);
    const marked = cy().$(`.${MARK.focused}`);
    expect(marked.map((n) => n.id())).toEqual(["t3"]);
    // Another item is brought into view.
    again.rerender(page({ graph: BIG, focused: ["t40"] }));
    expect(view().y).not.toBeCloseTo(left.y, 0);
  });

  it("brings in the item a link names, over the view it was left in", async () => {
    const { unmount } = await open({ graph: BIG });
    press("zoom-in");
    const left = view();
    unmount();
    await open({ graph: BIG, focused: ["t40"] });
    expect(view().zoom).toBeGreaterThan(left.zoom);
  });
});

it("any other graph opens at no more than natural size, and keeps nothing", async () => {
  const { unmount, opened } = await open({ remember: undefined });
  expect(opened.zoom).toBe(1);
  press("zoom-out");
  unmount();
  await open({ remember: undefined });
  expectView(opened);
  expect(Object.keys(localStorage).filter((k) => k.includes("graph.view."))).toEqual([]);
});
