// Copyright (c) 2026 Kenneth Stott
// Canary: dddfe78a-84ff-4864-a849-c11008b664f8
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2281 (amended 2026-12-23): the lines between entities on the entity map, as the lanes preset
// draws them: each has a track of its own, and no line runs behind another's name.

import { describe, expect, it } from "vitest";
import type { At, EntityLink } from "../../graph3d/laneDiagram";
import type { GraphData } from "../../graph3d/graphModel";
import { besideNames, besideRoutes, sideLoops } from "../lanes";
import { textWidth } from "../model";
import { SIZE } from "../tokens";
import { laidOut } from "./laidOut";

describe("the entity map's lines", () => {
  const entity = (id: string) => ({
    id,
    type: "term" as const,
    label: id,
    entity: "resolved" as const,
  });
  const link = (name: string, from: string, to: string): EntityLink => ({
    name,
    from,
    to,
    hierarchical: false,
  });
  const data: GraphData = { nodes: ["vet", "pet", "customer"].map(entity), edges: [] };
  it("loops an entity's own relationships apart, left of every node", async () => {
    const names = ["BONDED_PAIR", "LITTERMATE", "SHARES_ENCLOSURE"];
    const { cy } = await laidOut(data, [
      ...names.map((n) => link(n, "pet", "pet")),
      link("TREATED_BY", "pet", "vet"),
    ]);
    const pet = cy.getElementById("pet");
    const items = [{ id: "pet", w: pet.data("w") as number, h: pet.data("h") as number }];
    const lines = names.map((label) => ({ id: label, source: "pet", target: "pet", label }));
    const reach = sideLoops(items, lines);
    const spans = names.map((n) => {
      const mid = -(reach.get(n) as number);
      const half = textWidth(n, SIZE.edgeLabel) / 2;
      return [mid - half, mid + half];
    });
    expect(spans[0][1]).toBeLessThan(-items[0].w / 2);
    expect(spans[1][1]).toBeLessThan(spans[0][0]);
    expect(spans[2][1]).toBeLessThan(spans[1][0]);
    // As drawn: cytoscape stands a loop's far side 1.4 steps out, less half its sweep.
    for (const n of names) {
      const loop = cy.edges().filter((e) => e.data("label") === n)[0];
      const out = parseFloat(String(loop.style("control-point-step-size"))) * 1.4;
      const sweep = Math.abs(parseFloat(String(loop.style("loop-sweep"))));
      expect(loop.style("loop-direction")).toBe("-90deg");
      expect(out * Math.cos(sweep / 2)).toBeCloseTo(reach.get(n) as number, 0);
    }
    const box = cy.getElementById("lane:entity");
    const left = box.position().x - (box.data("w") as number) / 2;
    expect(left).toBeLessThanOrEqual(pet.position().x + spans[2][0]);
    cy.destroy();
  });

  it("runs a relationship into an entity and one out of it on two tracks", async () => {
    const { cy } = await laidOut(data, [
      link("TREATED_BY", "pet", "vet"),
      link("ASKED_ABOUT", "customer", "pet"),
    ]);
    const tracks = [...besideRoutes(cy, "entity").values()].map((p) => p[1].x);
    expect(new Set(tracks).size).toBe(2);
    cy.destroy();
  });

  it("runs two relationships between one pair of entities on two tracks", async () => {
    const { cy } = await laidOut(data, [
      link("TREATED_BY", "pet", "vet"),
      link("REFERRED_TO", "pet", "vet"),
    ]);
    const routes = besideRoutes(cy, "entity");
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
    const routes = besideRoutes(cy, "entity");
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
  const many = (n: number, from: string, to: string) =>
    Array.from({ length: n }, (_, i) => link(`RELATIONSHIP_${i}`, from, to));

  for (const [name, links] of [
    ["two between one pair", many(2, "pet", "vet")],
    ["three between one pair", many(3, "pet", "vet")],
    ["six between one pair", many(6, "pet", "vet")],
    ["one each way", [link("TREATED_BY", "pet", "vet"), link("TREATS", "vet", "pet")]],
    [
      "a pair's two and one from a third entity",
      [...many(2, "pet", "vet"), link("ASKED_ABOUT", "customer", "pet")],
    ],
    [
      "three entities in a ring",
      [link("A_B", "vet", "pet"), link("B_C", "pet", "customer"), link("C_A", "customer", "vet")],
    ],
  ] as [string, EntityLink[]][])
    it(`runs no line behind another's name, and no name over another: ${name}`, async () => {
      const { cy } = await laidOut(data, links);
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
