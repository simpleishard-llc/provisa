// Copyright (c) 2026 Kenneth Stott
// Canary: 397a5978-3793-45c5-a167-37925b5f8b9f
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2239: the node a graph is about is selected as the graph opens, and lights nothing until it is
// hovered. Every line of a term's graph was drawn in the highlight's colour and width, always, for
// the term reaches them all (maintainer, 2026-12-30). Another node picked lights its paths.
//
// The real cytoscape, headless (jsdom has no 2D context).

import { act, Profiler } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen } from "../../../test-utils/render";
import type { GraphSpec } from "../model";

interface Core {
  getElementById(id: string): {
    emit(e: { type: string; renderedPosition: { x: number; y: number } }): void;
    hasClass(c: string): boolean;
  };
  $(sel: string): { map<T>(f: (e: { id(): string }) => T): T[] };
}
const made = vi.hoisted(() => ({ cores: [] as unknown[] }));

vi.mock("cytoscape", async (importOriginal) => {
  type Real = ((...a: unknown[]) => unknown) & { use: (e: unknown) => void };
  const real = (await importOriginal<{ default: Real }>()).default;
  const make = (...args: unknown[]) => {
    if (typeof args[0] === "string") return real(...args);
    const o = args[0] as Record<string, unknown>;
    const cy = real({ ...o, container: undefined, headless: true, styleEnabled: true });
    made.cores.push(cy);
    return cy;
  };
  return { default: Object.assign(make, { use: real.use.bind(real) }) };
});

import { ProvisaGraph } from "../ProvisaGraph";
import { MARK } from "../stylesheet";

const GRAPH: GraphSpec = {
  nodes: [
    { id: "a", type: "term", name: "Shelter", lane: "terms" },
    { id: "c", type: "table", name: "beds", lane: "tables" },
    { id: "d", type: "column", name: "bed_count", lane: "columns" },
  ],
  edges: [
    { id: "ac", source: "a", target: "c" },
    { id: "cd", source: "c", target: "d" },
  ],
};
const LANES = {
  lanes: [
    { id: "columns", title: "Columns" },
    { id: "tables", title: "Tables" },
    { id: "terms", title: "Terms" },
  ],
};

/** The graph about ``a``, drawn with ``selected`` picked. */
const drawn = async (selected: string): Promise<Core> => {
  render(
    <ProvisaGraph
      graph={GRAPH}
      preset="lanes"
      lanes={LANES}
      testId="g"
      exportName="g"
      opensOn="a"
      selected={selected}
    />,
  );
  await vi.waitFor(() => expect(screen.queryByTestId("g-laying-out")).not.toBeInTheDocument());
  return made.cores[made.cores.length - 1] as Core;
};
const marked = (cy: Core, mark: string) => cy.$(`.${mark}`).map((e) => e.id());

beforeEach(() => {
  made.cores = [];
  vi.stubGlobal(
    "ResizeObserver",
    class {
      observe() {}
      disconnect() {}
    },
  );
});
afterEach(() => vi.unstubAllGlobals());

describe("the lines of a graph about a node", () => {
  it("are at rest as it opens, the node marked selected", async () => {
    const cy = await drawn("a");
    expect(cy.getElementById("a").hasClass(MARK.picked)).toBe(true);
    expect(marked(cy, MARK.lit)).toEqual([]);
    expect(marked(cy, MARK.faded)).toEqual([]);
  });

  it("are lit while the node is hovered", async () => {
    const cy = await drawn("a");
    act(() =>
      cy.getElementById("a").emit({ type: "mouseover", renderedPosition: { x: 10, y: 10 } }),
    );
    expect(marked(cy, MARK.lit)).toEqual(["ac"]);
  });

  it("are lit from another node picked", async () => {
    const cy = await drawn("d");
    expect(marked(cy, MARK.lit)).toEqual(["cd"]);
    expect(marked(cy, MARK.faded)).toEqual(["a", "ac"]);
  });

  // The commit that takes the notice away is the first the drawing is seen in: the marks are on it
  // by then, not an effect later (a loaded machine reads the drawing in between).
  it("are marked in the very commit that shows the drawing", async () => {
    const shown: { picked: boolean; lit: string[] }[] = [];
    const onRender = () => {
      const cy = made.cores[made.cores.length - 1] as Core | undefined;
      if (!cy || screen.queryByTestId("g-laying-out")) return;
      shown.push({
        picked: cy.getElementById("d").hasClass(MARK.picked),
        lit: marked(cy, MARK.lit),
      });
    };
    render(
      <Profiler id="g" onRender={onRender}>
        <ProvisaGraph
          graph={GRAPH}
          preset="lanes"
          lanes={LANES}
          testId="g"
          exportName="g"
          opensOn="a"
          selected="d"
        />
      </Profiler>,
    );
    await vi.waitFor(() => expect(shown.length).toBeGreaterThan(0));
    expect(shown[0]).toEqual({ picked: true, lit: ["cd"] });
  });
});
