// Copyright (c) 2026 Kenneth Stott
// Canary: dddfe78a-84ff-4864-a849-c11008b664f8
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2174: the lines between terms that stand side by side in the ontology's term lane, as the lanes
// preset draws them: each has a track of its own, and no line runs behind another's name.

import { describe, expect, it } from "vitest";
import type { At } from "../../graph3d/laneDiagram";
import type { GraphData, GraphEdge } from "../../graph3d/graphModel";
import { besideNames, besideRoutes } from "../lanes";
import { laidOut } from "./laidOut";

describe("the lines between terms", () => {
  const link = (label: string, a: string, b: string): GraphEdge => ({
    id: `term_edge:${a}>${b}:${label}`,
    a,
    b,
    kind: "term_edge",
    label,
  });
  const terms = (links: GraphEdge[]): GraphData => ({
    nodes: ["vet", "pet", "customer"].map((id) => ({ id, type: "term", label: id })),
    edges: links,
  });

  it("runs a line into a term and one out of it on two tracks", async () => {
    const { cy } = await laidOut(
      terms([link("RELATED_TO", "pet", "vet"), link("SYNONYM_OF", "customer", "pet")]),
    );
    const tracks = [...besideRoutes(cy, "term").values()].map((p) => p[1].x);
    expect(new Set(tracks).size).toBe(2);
    cy.destroy();
  });

  it("runs two lines between one pair of terms on two tracks", async () => {
    const { cy } = await laidOut(
      terms([link("RELATED_TO", "pet", "vet"), link("ANTONYM_OF", "pet", "vet")]),
    );
    const routes = besideRoutes(cy, "term");
    expect(new Set([...routes.values()].map((p) => p[1].x)).size).toBe(2);
    const drawn = cy.edges().map((e) => ({
      id: e.id(),
      source: e.source().id(),
      target: e.target().id(),
      label: e.data("label") as string,
    }));
    const [a, b] = [...besideNames(routes, drawn).values()].sort((p, q) => p.x1 - q.x1);
    expect(a.x2 < b.x1 || a.y2 < b.y1 || b.y2 < a.y1).toBe(true);
    cy.destroy();
  });

  // Every line of the diagram, with its route beside the lane, its name's box and its ends as drawn.
  const drawnBeside = (cy: Awaited<ReturnType<typeof laidOut>>["cy"]) => {
    const routes = besideRoutes(cy, "term");
    const names = besideNames(
      routes,
      cy.edges().map((e) => ({
        id: e.id(),
        source: e.source().id(),
        target: e.target().id(),
        label: e.data("label") as string,
      })),
    );
    const label = (id: string) => cy.getElementById(id).data("label") as string;
    return { routes, names, label };
  };
  /** The term link types drawn beside the lane. */
  const ASSOCIATIONS = [
    "RELATED_TO",
    "SYNONYM_OF",
    "PREFERRED_TERM_FOR",
    "TRANSLATION_OF",
    "ANTONYM_OF",
  ];
  const many = (n: number, from: string, to: string) =>
    ASSOCIATIONS.slice(0, n).map((label) => link(label, from, to));

  for (const [name, links] of [
    ["two between one pair", many(2, "pet", "vet")],
    ["three between one pair", many(3, "pet", "vet")],
    ["five between one pair", many(5, "pet", "vet")],
    ["one each way", [link("RELATED_TO", "pet", "vet"), link("SYNONYM_OF", "vet", "pet")]],
    [
      "a pair's two and one from a third term",
      [...many(2, "pet", "vet"), link("SYNONYM_OF", "customer", "pet")],
    ],
    [
      "three terms in a ring",
      [
        link("RELATED_TO", "vet", "pet"),
        link("SYNONYM_OF", "pet", "customer"),
        link("ANTONYM_OF", "customer", "vet"),
      ],
    ],
  ] as [string, GraphEdge[]][])
    it(`runs no line behind another's name, and no name over another: ${name}`, async () => {
      const { cy } = await laidOut(terms(links));
      const { routes, names, label } = drawnBeside(cy);
      expect(names.size).toBe(links.length);
      const hidden: string[] = [];
      for (const [id, b] of names) {
        for (const [other, path] of routes) {
          if (other === id) continue;
          for (let i = 0; i < 3; i++) {
            const [p, q] = [path[i], path[i + 1]];
            if (
              Math.min(p.x, q.x) < b.x2 &&
              Math.max(p.x, q.x) > b.x1 &&
              Math.min(p.y, q.y) < b.y2 &&
              Math.max(p.y, q.y) > b.y1
            )
              hidden.push(`${label(other)} behind ${label(id)}`);
          }
        }
        for (const [other, o] of names)
          if (other > id && o.x1 < b.x2 && b.x1 < o.x2 && o.y1 < b.y2 && b.y1 < o.y2)
            hidden.push(`${label(other)} on ${label(id)}`);
      }
      expect(hidden).toEqual([]);
      // Each line leaves and enters on its node's side, where it is drawn to.
      for (const [id, path] of routes) {
        const e = cy.getElementById(id);
        for (const [end, at, drawn] of [
          [e.data("source"), path[0], e.style("source-endpoint")],
          [e.data("target"), path[3], e.style("target-endpoint")],
        ] as [string, At, string][]) {
          const n = cy.getElementById(end);
          const drop = at.y - n.position().y;
          expect(Math.abs(drop)).toBeLessThan((n.data("h") as number) / 2);
          expect(parseFloat(drawn.split(" ")[1])).toBeCloseTo(drop, 3);
        }
      }
      cy.destroy();
    });
});
