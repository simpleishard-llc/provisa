// Copyright (c) 2026 Kenneth Stott
// Canary: 4577e2a6-fd51-4206-8dcb-daf23a34f6bd
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2368: the ontology's 2D graph stays fast at its cap. A box drew its text as its own SVG image,
// so 1500 terms built and decoded 1500 images; now a name-only box draws its name as its cytoscape
// label (one cached texture each, no image), and a name is drawn only at a zoom it can be read at.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import cytoscape from "cytoscape";
import type { GraphData, GraphEdge, GraphNode } from "../graphModel";
import { laneDiagram } from "../laneDiagram";
import { laneGraph } from "../laneGraph";
import { GRAPH_NODE_CAPS } from "../../provisa-graph/cap";
import { TEXT_LEFT, graphElements } from "../../provisa-graph/model";
import { graphStylesheet } from "../../provisa-graph/stylesheet";
import { SIZE, graphTokens } from "../../provisa-graph/tokens";

/** ``n`` terms, each but the first narrower than the term a quarter of its index along. */
function terms(n: number): GraphData {
  const nodes: GraphNode[] = Array.from({ length: n }, (_, i) => ({
    id: `t:${i}`,
    type: "term",
    label: `term_${i}_${"abcdefgh".slice(0, (i % 8) + 1)}`,
    ...(i % 9 === 0 ? { status: "draft" as const } : {}),
  }));
  const edges: GraphEdge[] = nodes.slice(1).map((_, k) => {
    const i = k + 1;
    const b = Math.floor((i - 1) / 4);
    return {
      id: `term_edge:${i}>${b}`,
      a: `t:${i}`,
      b: `t:${b}`,
      kind: "term_edge",
      label: "KIND_OF",
    };
  });
  return { nodes, edges };
}

const CAP = GRAPH_NODE_CAPS.ontology2d;

function elementsAtCap() {
  const data = terms(CAP);
  const graph = laneGraph(
    laneDiagram(data, data, new Set()),
    (n) => `+${n} columns`,
    (k) => k,
    (g) => g,
    (r) => r,
  );
  return graphElements(graph);
}

describe("the ontology's 2D boxes at the cap", () => {
  it("builds no text image for any box: each name is its cytoscape label", () => {
    const elements = elementsAtCap();
    const cy = cytoscape({
      headless: true,
      styleEnabled: true,
      elements: elements as unknown as Parameters<typeof cytoscape>[0]["elements"],
      style: graphStylesheet(graphTokens(false)) as unknown as Parameters<
        typeof cytoscape
      >[0]["style"],
    });
    const boxes = cy.nodes('[kind = "node"]');
    const looks = boxes.map((n) => ({
      id: n.id(),
      image: String(n.style("background-image")),
      label: n.style("label") as string,
      title: n.data("title") as string,
      halign: n.style("text-halign") as string,
      marginX: n.style("text-margin-x") as string,
      minZoomed: n.style("min-zoomed-font-size") as string,
    }));
    cy.destroy();
    expect(looks).toHaveLength(CAP);
    const images = looks.filter((l) => l.image.includes("data:image"));
    expect(images.map((l) => l.id)).toEqual([]);
    for (const l of looks) {
      expect(l.label, l.id).toBe(l.title);
      expect(l.label.length, l.id).toBeGreaterThan(0);
      // Where its card drew it: from past the band.
      expect(l.halign, l.id).toBe("left-inside");
      expect(l.marginX, l.id).toBe(`${TEXT_LEFT}px`);
      expect(l.minZoomed, l.id).toBe(`${SIZE.minLabel}px`);
    }
  });
});

describe("a name at the zoom it can be read at", () => {
  // Cytoscape's own renderer decides whether a label is drawn; jsdom has no canvas, so a 2D
  // context that draws nothing stands in for the browser's.
  const ctx = new Proxy(
    {},
    {
      get: (_t, k) =>
        k === "measureText"
          ? (s: string) => ({ width: s.length * 6, actualBoundingBoxDescent: 2 })
          : k === "getImageData"
            ? () => ({ data: new Uint8ClampedArray(4) })
            : k === "canvas"
              ? document.createElement("canvas")
              : () => undefined,
      set: () => true,
    },
  );
  beforeEach(() => {
    vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockImplementation(
      () => ctx as unknown as CanvasRenderingContext2D,
    );
  });
  afterEach(() => vi.restoreAllMocks());

  it("is drawn zoomed in and hidden below the readable zoom, its box still drawn", () => {
    const container = document.createElement("div");
    Object.defineProperty(container, "clientWidth", { value: 1280 });
    Object.defineProperty(container, "clientHeight", { value: 800 });
    document.body.appendChild(container);
    const cy = cytoscape({
      container,
      elements: elementsAtCap().slice(0, 40) as unknown as Parameters<
        typeof cytoscape
      >[0]["elements"],
      style: graphStylesheet(graphTokens(false)) as unknown as Parameters<
        typeof cytoscape
      >[0]["style"],
      layout: { name: "grid" },
      // A screen pixel per graph pixel at zoom 1, as on a standard display.
      pixelRatio: 1,
    } as unknown as Parameters<typeof cytoscape>[0]);
    const r = (
      cy as unknown as { renderer(): { eleTextBiggerThanMin(e: unknown): boolean } }
    ).renderer();
    const box = cy.getElementById("t:0");
    const drawnAt = (zoom: number) => {
      cy.zoom(zoom);
      return r.eleTextBiggerThanMin(box);
    };
    // The readable zoom: the name's size on screen reaches SIZE.minLabel.
    const readable = SIZE.minLabel / SIZE.name;
    const got = { zoomedIn: drawnAt(1.5), atOne: drawnAt(1), out: drawnAt(readable / 2) };
    // Zoomed out, every box is still drawn: only its text is not.
    const boxes = cy.nodes('[kind = "node"]');
    const hidden = boxes.filter(
      (n) => n.style("display") === "none" || n.style("visibility") === "hidden",
    ).length;
    cy.destroy();
    container.remove();
    expect(readable).toBeGreaterThan(0.25);
    expect(readable).toBeLessThan(1);
    expect(got).toEqual({ zoomedIn: true, atOne: true, out: false });
    expect(boxes.length).toBeGreaterThan(0);
    expect(hidden).toBe(0);
  });
});
