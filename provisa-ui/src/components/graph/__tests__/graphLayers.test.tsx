// Copyright (c) 2026 Kenneth Stott
// Canary: 871dc852-da26-4e8c-806d-7156bbad6d57
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// The graph's own layers stay under the shared ones. What is drawn over the canvas (a node's ring,
// its menu) is ordered within the canvas alone, the full-size view is under every dialog, menu and
// Polly's panel, and a dialog opening closes the ring.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { act, render, screen } from "../../../test-utils/render";

// The real cytoscape, without a canvas renderer: jsdom has no 2D context.
vi.mock("cytoscape", async (importOriginal) => {
  const real = (await importOriginal<{ default: (...a: unknown[]) => unknown }>()).default as ((
    ...a: unknown[]
  ) => unknown) & { use: (e: unknown) => void };
  const headless = Object.assign(
    (...args: unknown[]) =>
      // cytoscape("layout", "fcose"): the graph component's registry lookup, passed through.
      typeof args[0] === "string"
        ? real(...args)
        : real({
            ...(args[0] as Record<string, unknown>),
            container: undefined,
            headless: true,
            styleEnabled: true,
          }),
    { use: real.use.bind(real) },
  );
  return { default: headless };
});

import { getDefaultZIndex } from "@mantine/core";
import { GraphCanvas } from "../GraphCanvas";
import { Neo4jExportModal } from "../Neo4jExportModal";
import type { CanvasProps } from "../canvas/canvas-types";
import type { CyInstance } from "../cytoscape-types";
import type { GEdge, GNode } from "../graph-model";

const node = (id: number): GNode => ({
  id,
  label: "ex:Thing",
  tableLabel: "ex:Thing",
  properties: { name: String(id), iri: `https://x/${id}` },
});
const key = (n: GNode) => `${n.label}:${n.id}`;
const edge = (a: GNode, b: GNode): GEdge => ({
  identity: `e${a.id}-${b.id}`,
  start: a.id,
  end: b.id,
  type: "ex:rel",
  properties: {},
  startNode: a,
  endNode: b,
});
const graph = (ns: GNode[], es: GEdge[]) => ({
  nodes: new Map(ns.map((n) => [key(n), n])),
  edges: new Map(es.map((e) => [e.identity, e])),
});

const [A, B] = [1, 2].map(node);

const BASE_PROPS: Omit<CanvasProps, "nodes" | "edges"> = {
  overlayNodes: new Map(),
  overlayEdges: new Map(),
  onSelect: vi.fn(),
  colorOverrides: {},
  sizeOverrides: {},
  labelProperty: {},
  sizeByProperty: {},
  sizeMultiplier: {},
  relLineOverrides: {},
  onExcludeNode: vi.fn(),
  pkMap: {},
  labelToTableLabel: {},
  relationships: [],
  showingChildrenNatural: new Set(),
  onToggleChildren: vi.fn(),
  onToggleChildrenBatch: vi.fn(),
  showingChildrenCircular: new Set(),
  onToggleChildrenCircular: vi.fn(),
  showingParents: new Set(),
  onToggleParents: vi.fn(),
  onToggleParentsBatch: vi.fn(),
  showingParentsCircular: new Set(),
  onToggleParentsCircular: vi.fn(),
  clusterLevel: "none",
  exportName: "cypher-graph",
};

beforeEach(() => {
  vi.stubGlobal(
    "ResizeObserver",
    class {
      observe() {}
      disconnect() {}
    },
  );
});
afterEach(() => vi.unstubAllGlobals());

const css = readFileSync(resolve(__dirname, "../../../pages/GraphPage.css"), "utf8");
function rule(selector: string): string {
  const at = css.indexOf(`\n${selector} {`);
  if (at < 0) throw new Error(`no rule ${selector}`);
  return css.slice(at, css.indexOf("}", at));
}

describe("the graph's layers", () => {
  it("the canvas is a stacking context of its own", () => {
    expect(rule(".gf-canvas-wrap")).toMatch(/isolation:\s*isolate/);
  });

  it("the full-size view is under the dialogs, Polly's panel and the menus", () => {
    const z = (selector: string) => Number(/z-index:\s*(\d+)/.exec(rule(selector))?.[1]);
    const layers = [".gf-modal-overlay", ".gf-frame.gf-expanded", ".gf-modal-frame"].map(z);
    // The page is dimmed, the frame over it, its header over the frame.
    expect(layers).toEqual([...layers].sort((a, b) => a - b));
    expect(Math.max(...layers)).toBeLessThan(getDefaultZIndex("modal"));
  });

  it("a dialog opening closes a node's ring", async () => {
    let cy: CyInstance | null = null;
    const g = graph([A, B], [edge(A, B)]);
    const page = (exporting: boolean) => (
      <>
        <GraphCanvas {...BASE_PROPS} {...g} onCyReady={(c) => c && (cy = c)} />
        {exporting && (
          <Neo4jExportModal
            nodes={[A, B]}
            edges={[]}
            queries={[]}
            roleHeader={undefined}
            domains={null}
            onClose={vi.fn()}
          />
        )}
      </>
    );
    const { container, rerender } = render(page(false));
    const ring = () => container.querySelector(".gf-node-ring-menu");
    // cytoscape builds an emitted event from an object as from a pointer's.
    const tapped = cy!.$id(key(A)) as unknown as { emit: (e: object) => void };
    act(() => tapped.emit({ type: "tap", position: { x: 10, y: 10 } }));
    expect(ring()).not.toBeNull();
    rerender(page(true));
    expect(await screen.findByTestId("neo4j-url-input")).toBeInTheDocument();
    expect(ring()).toBeNull();
  });
});

describe("the rows of the sidebar's pills", () => {
  it("are as far apart between two lists as within one", () => {
    const gap = /[^-]gap:\s*([^;]+);/.exec(rule(".graph-label-list"))?.[1];
    expect(gap).toBe("var(--pill-row-gap)");
    expect(rule(".graph-label-list + .graph-label-list")).toContain(`margin-top: ${gap};`);
  });
});
