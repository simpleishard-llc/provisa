// Copyright (c) 2026 Kenneth Stott
// Canary: 705a225e-6874-48aa-a81d-8948910a7e22
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2281, REQ-2277: in a record's related records every line's name can be read. A force layout
// drew a line shorter than its name, and the record in the middle covered the name's end.

import { describe, expect, it } from "vitest";
import cytoscape from "cytoscape";
import type { CyInstance } from "../../graph/cytoscape-types";
import { graphElements } from "../model";
import {
  drawNames,
  drawOrder,
  layLines,
  placeNames,
  spreadForNames,
  type NamedLine,
} from "../names";
import { labelSize } from "../pairs";
import { graphStylesheet } from "../stylesheet";
import { graphTokens } from "../tokens";

type Pt = { x: number; y: number };

const node = (id: string, x: number, y: number, w = 90, h = 38) => ({ id, x, y, w, h });
const nodesOf = (...ns: ReturnType<typeof node>[]) => new Map(ns.map((n) => [n.id, n]));
const line = (label: string, source: string, target: string): NamedLine => ({
  id: `${label}|${source}|${target}`,
  source,
  target,
  label,
});

/** The names of ``lines`` drawn between ``nodes`` after they are spread. */
function drawn(nodes: ReturnType<typeof nodesOf>, lines: NamedLine[]) {
  const apart = spreadForNames(nodes, lines);
  return { apart, names: placeNames(apart, lines, layLines(apart, lines)) };
}

/** What covers a name: a node or another name. */
function covered(nodes: ReturnType<typeof nodesOf>, lines: NamedLine[], at: Map<string, Pt>) {
  const boxes = [
    ...[...nodes.values()].map((n) => ({ ...n, name: false })),
    ...lines
      .filter((k) => k.label !== "")
      .map((k) => ({ id: k.id, ...(at.get(k.id) as Pt), ...labelSize(k.label), name: true })),
  ];
  return boxes.flatMap((a, i) =>
    boxes
      .slice(i + 1)
      .filter((b) => a.name || b.name)
      .filter((b) => Math.abs(a.x - b.x) < (a.w + b.w) / 2 && Math.abs(a.y - b.y) < (a.h + b.h) / 2)
      .map((b) => `${a.id} and ${b.id}`),
  );
}

const cases: [string, ReturnType<typeof nodesOf>, NamedLine[]][] = [
  [
    "a record level with a neighbour nearer than the name is long",
    nodesOf(node("biscuit", 0, 0), node("vet", 130, 0)),
    [line("TREATED_BY \u00d72", "biscuit", "vet")],
  ],
  [
    "neighbours on every side",
    nodesOf(
      node("biscuit", 0, 0),
      node("vet", 120, 10),
      node("inquiry", -110, 20),
      node("shelter", 15, 70),
      node("owner", 30, -70),
    ),
    [
      line("TREATED_BY \u00d72", "biscuit", "vet"),
      line("ASKED_ABOUT", "inquiry", "biscuit"),
      line("LIVES_AT", "biscuit", "shelter"),
      line("OWNED_BY", "biscuit", "owner"),
    ],
  ],
  [
    "two lines between one pair, one above the other",
    nodesOf(node("pet", 0, 0), node("vet", 0, 90)),
    [line("TREATED_BY", "pet", "vet"), line("REFERRED_TO", "pet", "vet")],
  ],
  [
    "three between one pair, one of them the other way",
    nodesOf(node("pet", 0, 0), node("vet", 100, 80)),
    [
      line("TREATED_BY", "pet", "vet"),
      line("REFERRED_TO", "pet", "vet"),
      line("REFERRED_THE_OWNER_OF", "vet", "pet"),
    ],
  ],
  [
    "a line across two others",
    nodesOf(node("a", 0, 0), node("b", 200, 0), node("c", 100, -90), node("d", 100, 90)),
    [line("RELATED_TO", "a", "b"), line("REPORTS_TO", "c", "d"), line("OWNS", "a", "c")],
  ],
  [
    "twelve neighbours in a ring",
    nodesOf(
      node("hub", 0, 0),
      ...Array.from({ length: 12 }, (_, i) =>
        node(`n${i}`, 150 * Math.cos((i * Math.PI) / 6), 150 * Math.sin((i * Math.PI) / 6)),
      ),
    ),
    Array.from({ length: 12 }, (_, i) => line("SUBSIDIARY_OF", `n${i}`, "hub")),
  ],
  [
    "a record's lines to itself",
    nodesOf(node("pet", 0, 0), node("vet", 0, -80)),
    [
      line("LITTERMATE", "pet", "pet"),
      line("BONDED_PAIR", "pet", "pet"),
      line("SHARES_ENCLOSURE", "pet", "pet"),
      line("TREATED_BY", "pet", "vet"),
    ],
  ],
];

describe("the names of a force-laid graph's lines", () => {
  for (const [name, nodes, lines] of cases)
    it(`are each clear of every node and every other name: ${name}`, () => {
      const { apart, names } = drawn(nodes, lines);
      const at = new Map([...names].map(([id, n]) => [id, n.at]));
      expect([...names.keys()].sort()).toEqual(lines.map((k) => k.id).sort());
      expect(covered(apart, lines, at)).toEqual([]);
    });

  it("move no node when every name has room, and stand at the middle of their lines", () => {
    const nodes = nodesOf(node("a", 0, 0), node("b", 400, 0));
    const { apart, names } = drawn(nodes, [line("OWNS", "a", "b")]);
    expect(apart).toEqual(nodes);
    expect(names.get("OWNS|a|b")?.at).toEqual({ x: 200, y: 0 });
  });

  it("have no other line under them where the nodes can stand clear", () => {
    // The last case's line runs up through the loops above its node.
    for (const [, nodes, lines] of cases.slice(0, 6))
      expect([...drawn(nodes, lines).names.values()].flatMap((n) => n.crossed)).toEqual([]);
  });

  it("are drawn over the lines that cannot stand clear of them", () => {
    // The line to the far node runs along the one to the near node, however far apart they stand.
    const nodes = nodesOf(node("a", 0, 0), node("b", 200, 0, 90, 20), node("c", 400, 4));
    const lines = [line("NEAR", "a", "b"), line("FAR", "a", "c")];
    const { names } = drawn(nodes, lines);
    expect(names.get("NEAR|a|b")?.crossed).toEqual(["FAR|a|c"]);
    const order = drawOrder(names);
    expect(order.get("NEAR|a|b")).toBeGreaterThan(order.get("FAR|a|c") as number);
  });

  it("are drawn where they are placed, and follow a node the reader moves without moving any", () => {
    const labels = ["TREATED_BY", "REFERRED_TO", "ASKED_ABOUT"];
    const cy = cytoscape({
      headless: true,
      styleEnabled: true,
      elements: graphElements({
        nodes: ["pet", "vet", "inquiry"].map((id) => ({
          id,
          type: "record" as const,
          name: id,
          lines: [{ text: "entity", key: true }],
        })),
        edges: labels.map((label, i) => ({
          id: label,
          source: "pet",
          target: i < 2 ? "vet" : "inquiry",
          label,
          arrow: "target" as const,
        })),
      }) as never,
      style: graphStylesheet(graphTokens(false)) as never,
      layout: { name: "preset" },
    });
    cy.getElementById("vet").position({ x: 60, y: 50 });
    cy.getElementById("inquiry").position({ x: -100, y: 0 });
    const check = () => {
      const nodes = new Map(
        cy
          .nodes()
          .map((n) => [
            n.id(),
            node(n.id(), n.position().x, n.position().y, n.width(), n.height()),
          ]),
      );
      const lines = labels.map((l, i) => ({ ...line(l, "pet", i < 2 ? "vet" : "inquiry"), id: l }));
      const laid = layLines(nodes, lines);
      const at = new Map(
        labels.map((l) => {
          const e = cy.getElementById(l);
          const a = laid.get(l)?.anchor as Pt;
          const move = (k: string) => parseFloat(String(e.style(k)));
          return [l, { x: a.x + move("text-margin-x"), y: a.y + move("text-margin-y") }];
        }),
      );
      expect(covered(nodes, lines, at)).toEqual([]);
    };
    drawNames(cy as unknown as CyInstance, true);
    check();
    cy.getElementById("inquiry").position({ x: 0, y: -300 });
    const before = cy.nodes().map((n) => ({ ...n.position() }));
    drawNames(cy as unknown as CyInstance, false);
    expect(cy.nodes().map((n) => ({ ...n.position() }))).toEqual(before);
    check();
    cy.destroy();
  });
});
