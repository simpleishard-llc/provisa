// Copyright (c) 2026 Kenneth Stott
// Canary: dd8970a6-4ce1-4b97-aefb-d4d4c3f15c15
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2459 (amended 2026-12-24, A TABLE THAT FEEDS AN ENTITY LOOKS DIFFERENT FROM ONE THAT REFERS TO
// IT): in the lane diagram the tables that feed the entity, and their columns, stand first in their
// lane, those that only refer to it after them, outlined and with dashed lines; what is a source is
// the entity's own confirmed sources. Measured on the positions the lanes leave (headless).

import { describe, expect, it } from "vitest";
import cytoscape from "cytoscape";
import type { Core } from "../../provisa-graph/core";
import type { CyCanvas } from "../../provisa-graph/cyCanvas";
import { runLanes } from "../../provisa-graph/lanes";
import { graphElements, standingsDrawn } from "../../provisa-graph/model";
import { graphStylesheet } from "../../provisa-graph/stylesheet";
import { graphTokens } from "../../provisa-graph/tokens";
import { sourcesByEntity } from "../entitySources";
import { SECTIONS, laneDiagram, laneMermaid, type EntityLink } from "../laneDiagram";
import { laneGraph } from "../laneGraph";
import { ENTITIES, PETS } from "./petEntityFixture";

const SOURCES = sourcesByEntity(ENTITIES);
const MAP: EntityLink[] = [];
const diagram = (map: boolean, focus: string[], sources = SOURCES) =>
  laneDiagram(PETS, PETS, new Set(), map ? MAP : null, { sources, focus });
const spec = (d: ReturnType<typeof diagram>) =>
  laneGraph(
    d,
    (n) => `+${n}`,
    (k) => k,
  );

const canvas: CyCanvas = {
  container: null as unknown as HTMLDivElement,
  run(layout, then) {
    layout.one("layoutstop", () => then?.());
    layout.run();
  },
  end: (cy) => cy.destroy(),
};

async function placed(d: ReturnType<typeof diagram>) {
  const graph = spec(d);
  const cy = cytoscape({
    headless: true,
    styleEnabled: true,
    elements: graphElements(graph) as never,
    style: graphStylesheet(graphTokens(false)) as never,
  }) as unknown as Core;
  await new Promise<void>((done) =>
    runLanes(
      cy,
      canvas,
      {
        lanes: d.lanes.map((l) => ({ id: l, title: l })),
        beside: d.beside,
        sections: SECTIONS.map((s) => ({ id: s, title: `part ${s}` })),
      },
      graph.edges.filter((e) => e.overlay),
      done,
    ),
  );
  return cy;
}

const box = (cy: Core, id: string) => {
  const n = cy.getElementById(id);
  const { x, y } = n.position();
  const [w, h] = [n.data("w") as number, n.data("h") as number];
  return { x1: x - w / 2, x2: x + w / 2, y1: y - h / 2, y2: y + h / 2 };
};

describe("what a table is to an entity", () => {
  it("is told by the focused entity's confirmed sources", () => {
    const d = diagram(true, ["term:1"]);
    expect(Object.fromEntries([...d.section].filter(([id]) => id.startsWith("t:")))).toEqual({
      "t:10": "source",
      "t:20": "reference",
      // vets feeds another entity and clinics is reached by a plain term: neither is pet's.
      "t:11": "other",
      "t:30": "other",
    });
    // A column stands with its table, a pet's mother included.
    expect(d.section.get("c:10:mother_id")).toBe("source");
    expect(d.section.get("c:20:pet_id")).toBe("reference");
    expect(d.section.get("more:t:20")).toBe("reference");
  });

  it("is told for every entity drawn when none is focused", () => {
    const d = diagram(false, []);
    expect(d.section.get("t:10")).toBe("source");
    expect(d.section.get("t:11")).toBe("source");
    expect(d.section.get("t:20")).toBe("reference");
    expect(d.entities).toBe(2);
  });

  it("is never guessed from a name: a table no source names only refers", () => {
    const d = diagram(
      true,
      ["term:1"],
      sourcesByEntity([{ term_id: 1, sources: [], hidden_sources: 0 }]),
    );
    expect(d.section.get("t:10")).toBe("reference");
  });

  it("is not told of a table that may be a source the reader is not shown", () => {
    const hidden = ENTITIES.map((e) => (e.term_id === 1 ? { ...e, hidden_sources: 1 } : e));
    const pet = diagram(true, ["term:1"], sourcesByEntity(hidden));
    expect(pet.section.get("t:10")).toBe("source");
    expect(pet.section.get("t:20")).toBe("other");
    expect(standingsDrawn(spec(pet))).toEqual(["source"]);
    // visits refers to the vet for certain, and may still feed the pet: it is not called a reference.
    expect(diagram(false, [], sourcesByEntity(hidden)).section.get("t:20")).toBe("other");
  });

  it("is not told while the sources are not read", () => {
    const d = laneDiagram(PETS, PETS, new Set(), MAP);
    expect(d.section.size).toBe(0);
    expect(d.refers.size).toBe(0);
    expect(standingsDrawn(spec(d))).toEqual([]);
  });
});

describe.each([
  ["the entity map", true],
  ["the ontology graph", false],
])("%s", (_name, map) => {
  it("stands the sources first in their lanes, each part titled, nothing overlapping", async () => {
    const d = diagram(map, ["term:1"]);
    const cy = await placed(d);
    for (const lane of ["table", "column"]) {
      const nodes = cy
        .nodes('[kind = "node"], [kind = "more"]')
        .filter((n) => n.data("lane") === lane)
        .map((n) => ({ id: n.id(), section: n.data("section") as string, ...box(cy, n.id()) }))
        .sort((a, b) => a.y1 - b.y1);
      const order = nodes.map((n) => SECTIONS.indexOf(n.section as never));
      expect(order).toEqual([...order].sort());
      expect(new Set(order).size).toBe(3);
      // The titles and the nodes, top to bottom, clear of each other and inside the lane's box.
      const titles = SECTIONS.map((s) => ({ id: s, ...box(cy, `section:${lane}:${s}`) }));
      const all = [...nodes, ...titles].sort((a, b) => a.y1 - b.y1);
      const hull = box(cy, `lane:${lane}`);
      all.forEach((n, i) => {
        if (i > 0) expect(n.y1).toBeGreaterThanOrEqual(all[i - 1].y2);
        expect(n.x1).toBeGreaterThanOrEqual(hull.x1);
        expect(n.x2).toBeLessThanOrEqual(hull.x2);
        expect(n.y1).toBeGreaterThanOrEqual(hull.y1);
      });
      for (const s of SECTIONS)
        expect(all[all.findIndex((n) => n.id === s) + 1]).toMatchObject({ section: s });
    }
    cy.destroy();
  });

  it("draws a source solid, a reference outlined and its lines dashed", async () => {
    const d = diagram(map, ["term:1"]);
    const graph = spec(d);
    const node = (id: string) => graph.nodes.find((n) => n.id === id);
    expect(node("t:10")?.standing).toBe("source");
    expect(node("c:10:microchip")?.standing).toBe("source");
    expect(node("t:20")?.standing).toBe("reference");
    expect(node("c:20:pet_id")?.standing).toBe("reference");
    expect(node("t:30")?.standing).toBeUndefined();
    expect(standingsDrawn(graph)).toEqual(["source", "reference"]);
    const dashed = (a: string, b: string) =>
      graph.edges.find((e) => [e.source, e.target].sort().join() === [a, b].sort().join())
        ?.dashed ?? false;
    expect(dashed("term:1", "c:10:microchip")).toBe(false);
    expect(dashed("t:10", "c:10:microchip")).toBe(false);
    expect(dashed("term:1", "c:20:pet_id")).toBe(true);
    expect(dashed("t:20", "c:20:pet_id")).toBe(true);
    // A pet's mother is a reference to a pet, held by a source table.
    expect(dashed("term:1", "c:10:mother_id")).toBe(true);
    expect(dashed("t:10", "c:10:mother_id")).toBe(false);
    // As drawn they differ in fill and border weight, not in color alone.
    const cy = await placed(d);
    const style = (id: string, k: string) => cy.getElementById(id).style(k) as string;
    expect(style("t:10", "background-fill")).toBe("linear-gradient");
    expect(style("t:20", "background-fill")).toBe("solid");
    // The outline hides the lines behind it, so none crosses its name.
    expect(Number(style("t:20", "background-opacity"))).toBe(1);
    expect(style("t:20", "border-width")).not.toBe(style("t:10", "border-width"));
    cy.destroy();
  });
});

describe("the Mermaid text", () => {
  it("holds a part for each, a reference's lines dotted", () => {
    const text = laneMermaid(
      diagram(true, ["term:1"]),
      (l) => l,
      (n) => `+${n}`,
      (s) => `part ${s}`,
    );
    const parts = [...text.matchAll(/subgraph lane_table_(\w+)\["part (\w+)"\]/g)].map((m) => m[1]);
    expect(parts).toEqual(["source", "reference", "other"]);
    const id = (label: string) => text.match(new RegExp(`(n\\d+)\\["${label}"\\]`))?.[1];
    expect(text).toContain(`${id("visits")} -.-> ${id("pet_id")}`);
    expect(text).toContain(`${id("pets")} --> ${id("microchip")}`);
  });
});
