// Copyright (c) 2026 Kenneth Stott
// Canary: 6d2f8a41-93c7-4b5e-a0f1-7c84e2b9d356
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2239: what is hovered lights its neighbourhood and the rest fades; once the pointer is out of
// the graph nothing is faded. Data > Lineage stayed muted after the pointer went from a node onto
// its group's card and out (maintainer, 2026-12-07).
//
// The real cytoscape, headless (jsdom has no 2D context), with elkjs's answer given by the test.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act } from "react";
import { fireEvent } from "@testing-library/react";
import { render, screen } from "../../../test-utils/render";
import type { GraphSpec } from "../model";

interface Ele {
  emit(e: { type: string; renderedPosition?: { x: number; y: number } }): void;
}
interface Core {
  getElementById(id: string): Ele;
  $(sel: string): { length: number };
}

const made = vi.hoisted(() => ({
  cores: [] as unknown[],
  asked: [] as { graph: unknown; resolve: (g: unknown) => void }[],
}));

vi.mock("elkjs/lib/elk.bundled.js", () => ({
  default: class {
    layout(graph: unknown) {
      return new Promise((resolve) => made.asked.push({ graph, resolve }));
    }
  },
}));

interface ElkGraph {
  x?: number;
  y?: number;
  children?: ElkGraph[];
}
/** ELK's answer: every node at a place of its own, 300 apart. */
const placed = (graph: ElkGraph): ElkGraph => ({
  ...graph,
  x: graph.x ?? 0,
  y: graph.y ?? 0,
  children: graph.children?.map((c, i) => ({ ...placed(c), x: i * 300, y: i * 300 })),
});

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

// Lineage's shape: tables as groups, their fields as nodes, lines between fields.
const LINEAGE: GraphSpec = {
  groups: [
    { id: "src", label: "pet_store.pets" },
    { id: "dim", label: "pet_store.dim_pet" },
    { id: "other", label: "pet_store.orders" },
  ],
  nodes: [
    { id: "src.id", type: "column", name: "id", parent: "src" },
    { id: "dim.pet_id", type: "column", name: "pet_id", parent: "dim" },
    { id: "other.id", type: "column", name: "id", parent: "other" },
    { id: "other.total", type: "column", name: "total", parent: "other" },
  ],
  edges: [
    { id: "e1", source: "src.id", target: "dim.pet_id" },
    { id: "e2", source: "other.id", target: "other.total" },
  ],
};

const AT = { x: 10, y: 10 };

const drawn = async () => {
  render(<ProvisaGraph graph={LINEAGE} preset="flow" testId="g" exportName="g" />);
  await act(async () => {
    await vi.waitFor(() => expect(made.asked).toHaveLength(1));
  });
  await act(async () => made.asked[0].resolve(placed(made.asked[0].graph as ElkGraph)));
  await act(async () => {
    await vi.waitFor(() => expect(screen.queryByTestId("g-laying-out")).not.toBeInTheDocument());
  });
  return made.cores[made.cores.length - 1] as Core;
};

const faded = (cy: Core) => cy.$(`.${MARK.faded}`).length;
const on = (cy: Core, id: string, type: string) =>
  act(() => cy.getElementById(id).emit({ type, renderedPosition: AT }));
const stage = () => screen.getByTestId("g").querySelector(".pg-stage") as HTMLElement;

beforeEach(() => {
  made.cores = [];
  made.asked = [];
  vi.stubGlobal(
    "ResizeObserver",
    class {
      observe() {}
      disconnect() {}
    },
  );
});
afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe("leaving the graph undims it", () => {
  it("fades the rest while a node is hovered", async () => {
    const cy = await drawn();
    await on(cy, "dim.pet_id", "mouseover");
    expect(faded(cy)).toBeGreaterThan(0);
  });

  it("clears every fade when the pointer leaves the graph from a hovered node", async () => {
    const cy = await drawn();
    await on(cy, "dim.pet_id", "mouseover");
    // The pointer leaves the canvas: no cytoscape mouseout need come first.
    act(() => {
      fireEvent.mouseLeave(stage());
    });
    expect(faded(cy)).toBe(0);
  });

  it("clears every fade when the pointer goes from a node onto its group's card and out", async () => {
    const cy = await drawn();
    await on(cy, "dim.pet_id", "mouseover");
    await on(cy, "dim.pet_id", "mouseout");
    await on(cy, "dim", "mouseover");
    // Hovering a group lights nothing.
    expect(faded(cy)).toBe(0);
    await on(cy, "dim", "mouseout");
    act(() => {
      fireEvent.mouseLeave(stage());
    });
    expect(faded(cy)).toBe(0);
  });

  it("clears every fade when the pointer leaves from a group's card without a mouseout", async () => {
    const cy = await drawn();
    await on(cy, "dim.pet_id", "mouseover");
    await on(cy, "dim", "mouseover");
    act(() => {
      fireEvent.mouseLeave(stage());
    });
    expect(faded(cy)).toBe(0);
  });
});
