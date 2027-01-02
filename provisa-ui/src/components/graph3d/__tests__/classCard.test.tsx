// Copyright (c) 2026 SimpleIsHard LLC
// Canary: 7c2ff2fb-2c9d-47de-b13a-132e7afd6bd7
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2141 (amended 2026-12-07, CLASSES AND PROPERTIES SHOWN): a term node's role is told by more than
// its colour, and its card in the 3D graph stays open, is reached by keyboard and holds the links the
// term list's card holds. three.js is a stub: the scene's callbacks are called as its pointer does.

import { act } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor, within } from "../../../test-utils/render";
import type { GraphData } from "../graphModel";

type Hover = (h: { kind: "node" | "edge"; id: string } | null, x: number, y: number) => void;
const scene = vi.hoisted(() => ({ hover: null as unknown }));
vi.mock("../graphScene", () => ({
  GraphScene: class {
    constructor(_c: unknown, _l: unknown, callbacks: { onHover: unknown }) {
      scene.hover = callbacks.onHover;
      for (const m of [
        "setTheme",
        "setRotate",
        "setGrid",
        "dispose",
        "resetView",
        "setHover",
        "setData",
        "setSelected",
        "focus",
        "setFlat",
        "setArcs",
        "watchView",
        "readerView",
        "showView",
      ])
        (this as Record<string, unknown>)[m] = vi.fn();
    }
    standsAt() {
      return { x: 0, y: 0 };
    }
  },
}));
vi.mock("../../../context/AuthContext", () => ({
  useAuth: () => ({ capabilities: ["glossary_read"] }),
}));
vi.mock("../../../api/glossary", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../api/glossary")>()),
  fetchClassProperties: async () => ({
    classes: [],
    properties: [],
    refers_to: [{ term_id: 2, name: "owner" }],
    referred_to_by: [],
  }),
}));

import { ModalLayout } from "../../modal/ModalLayout";
import { GraphLegend, GraphStage, type StageState } from "../GraphStage";
import { laneDiagram } from "../laneDiagram";
import { laneGraph } from "../laneGraph";
import { ROLE_MARK } from "../nodeLook";

const GRAPH: GraphData = {
  nodes: [
    { id: "term:1", type: "term", label: "pet", role: "class" },
    { id: "term:2", type: "term", label: "owner", role: "class" },
    { id: "term:3", type: "term", label: "pet color", role: "property" },
    { id: "term:4", type: "term", label: "companion", role: "concept" },
  ],
  edges: [],
};
const state: StageState = {
  graph: GRAPH,
  at: new Map(),
  frame: 0,
  flat: false,
  layout: "force",
  selected: null,
  setSelected: vi.fn(),
  hover: null,
  setHover: vi.fn(),
  rotate: false,
  setRotate: vi.fn(),
  grid: false,
  sources: null,
};
const toggle = { value: false, onChange: vi.fn() };
const stage = (
  <GraphStage
    s={state}
    command={null}
    exportName="g"
    testId="stage"
    controls={{ testId: "c", onReset: vi.fn(), rotate: toggle }}
  />
);
const draw = async () => {
  scene.hover = null;
  render(stage);
  await waitFor(() => expect(scene.hover).not.toBeNull());
};
const hover: Hover = (h, x, y) => act(() => (scene.hover as Hover)(h, x, y));
const tip = () => screen.queryByTestId("stage-tip");
const pause = (ms: number) => act(() => new Promise<void>((r) => setTimeout(r, ms)));

beforeEach(() => vi.clearAllMocks());

describe("a term's role marker", () => {
  it("is a form of its own for each role, keyed by the legend", () => {
    expect(new Set(Object.values(ROLE_MARK)).size).toBe(3);
    render(<GraphLegend graph={GRAPH} />);
    for (const role of ["class", "property", "concept"] as const)
      expect(screen.getByTestId(`legend-mark-${role}`)).toHaveTextContent(ROLE_MARK[role]);
  });

  it("is a word on its box in 2D", () => {
    const spec = laneGraph(
      laneDiagram(GRAPH, GRAPH, new Set()),
      String,
      (k) => k,
      (g) => g,
      (r) => `role:${r}`,
    );
    expect(spec.nodes.find((n) => n.id === "term:3")?.lines).toEqual([
      { text: "role:property", key: true },
    ]);
  });
});

describe("a Class's card in the 3D graph", () => {
  it("names the role and links what the term list's card links", async () => {
    await draw();
    hover({ kind: "node", id: "term:1" }, 10, 10);
    expect(tip()).toHaveTextContent("class");
    const link = await within(tip() as HTMLElement).findByRole("link", { name: "owner" });
    expect(link).toHaveAttribute("href", "/context/ontology?term=2");
  });

  it("stands still over its node, and stays while the pointer is on it", async () => {
    await draw();
    hover({ kind: "node", id: "term:1" }, 10, 10);
    const at = (tip() as HTMLElement).style.transform;
    hover({ kind: "node", id: "term:1" }, 30, 40);
    expect((tip() as HTMLElement).style.transform).toBe(at);
    hover(null, 0, 0);
    fireEvent.mouseEnter(tip() as HTMLElement);
    await pause(450);
    expect(tip()).toBeInTheDocument();
    fireEvent.mouseLeave(tip() as HTMLElement);
    expect(tip()).toBeNull();
  });

  it("goes once the pointer has left its node for good", async () => {
    await draw();
    hover({ kind: "node", id: "term:1" }, 10, 10);
    hover(null, 0, 0);
    await pause(450);
    expect(tip()).toBeNull();
  });

  it("gives a Concept a card with no lists, gone with the pointer", async () => {
    await draw();
    hover({ kind: "node", id: "term:4" }, 10, 10);
    expect(tip()).toHaveTextContent("concept");
    expect(within(tip() as HTMLElement).queryByRole("link")).toBeNull();
    hover(null, 0, 0);
    expect(tip()).toBeNull();
  });

  it("is reached by keyboard: arrows step the terms, Enter goes in, Escape comes back", async () => {
    await draw();
    const canvas = screen.getByRole("application");
    act(() => canvas.focus());
    // By name: owner, pet, pet color.
    fireEvent.keyDown(canvas, { key: "ArrowRight" });
    expect(tip()).toHaveTextContent("owner");
    fireEvent.keyDown(canvas, { key: "ArrowRight" });
    expect(within(tip() as HTMLElement).getByText("pet")).toBeInTheDocument();
    fireEvent.keyDown(canvas, { key: "Enter" });
    expect(tip()).toHaveFocus();
    await within(tip() as HTMLElement).findByRole("link", { name: "owner" });
    fireEvent.keyDown(tip() as HTMLElement, { key: "Escape" });
    expect(tip()).toBeNull();
    expect(canvas).toHaveFocus();
  });

  it("takes Escape before the dialog the graph is expanded in", async () => {
    const close = vi.fn();
    scene.hover = null;
    render(
      <ModalLayout opened onClose={close} title="Graph">
        {stage}
      </ModalLayout>,
    );
    await waitFor(() => expect(scene.hover).not.toBeNull());
    const canvas = screen.getByRole("application", { hidden: true });
    fireEvent.keyDown(canvas, { key: "ArrowRight" });
    const link = await within(tip() as HTMLElement).findByText("owner", { selector: "a" });
    fireEvent.keyDown(link, { key: "Escape" });
    expect(tip()).toBeNull();
    fireEvent.keyDown(canvas, { key: "ArrowRight" });
    fireEvent.keyDown(canvas, { key: "Escape" });
    expect(tip()).toBeNull();
    expect(close).not.toHaveBeenCalled();
    fireEvent.keyDown(canvas, { key: "Escape" });
    expect(close).toHaveBeenCalled();
  });
});
