// Copyright (c) 2026 Kenneth Stott
// Canary: 2d94c7e1-6b38-4f15-a92e-f08b53d1c674
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2459 (amended 2026-12-25, ENTITIES ARE PEERS OF DOMAINS IN THE ERD): the automatic layout places
// an entity's box, collapsed or expanded, as it places a domain's: a box of its own with clear space
// around it. The diagram is the standard demo's, read from the config the demo installs.

import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { load } from "js-yaml";
import { describe, expect, it } from "vitest";
import type { EntityTables } from "../api/entities";
import { buildEntityElements, entityNodeId } from "../components/erd/erd-entities";
import { clearLines, placeIsolatedGrid, separateBoxes } from "../components/provisa-graph/arrange";
import type { CyInstance } from "../components/graph/cytoscape-types";
import { entityTable, rel } from "../test-utils/erdEntityFixture";
import { layOutErd } from "../test-utils/layOutErd";
import type { Domain, ListedColumn, ListedTable, Relationship } from "../types/admin";

interface DemoConfig {
  domains: { id: string; description: string }[];
  glossary_terms: {
    name: string;
    entity?: object;
    edges?: { to: string; rel_type: string }[];
  }[];
  tables: {
    table: string;
    alias?: string;
    domain_id: string;
    class_term?: string;
    view_sql?: string;
    columns?: { name: string; is_primary_key?: boolean; native_filter_type?: string }[];
  }[];
  relationships: {
    id: string;
    alias?: string;
    cardinality: string;
    source_table_id: string;
    source_column: string;
    target_table_id: string;
    target_column: string;
    via_table?: string;
    via_source_column?: string;
    via_target_column?: string;
    via_type_column?: string;
    via_type_value?: string;
  }[];
}
const DEMO = load(
  readFileSync(resolve(__dirname, "../../../config/provisa-install.yaml"), "utf8"),
) as DemoConfig;

const called = DEMO.tables.map((t) => t.alias ?? t.table);
/** A demo table's id: its place in the config. */
const idOf = (name: string): number => {
  const at = called.indexOf(name);
  if (at < 0) throw new Error(`the demo has no table ${name}`);
  return at + 1;
};
// As the ERD opens: parameterized tables are left out (REQ-2174).
const plain = DEMO.tables.filter((t) => !t.columns?.some((c) => c.native_filter_type));
const ENTITY_TERMS = DEMO.glossary_terms.filter((t) => t.entity !== undefined);
/** Whether the term is `entity` or a kind of it: a customer, a vet and an employee are each a party. */
const isKindOf = (term: string | undefined, entity: string): boolean =>
  term === entity ||
  (DEMO.glossary_terms.find((t) => t.name === term)?.edges ?? []).some(
    (e) => e.rel_type === "KIND_OF" && isKindOf(e.to, entity),
  );
const hubOf = (entity: string) => 1000 + ENTITY_TERMS.findIndex((t) => t.name === entity);

const TABLES: ListedTable[] = [
  ...plain.map((t) => {
    const name = t.alias ?? t.table;
    const columns = (t.columns ?? []).map(
      (c) =>
        ({
          columnName: c.name,
          computedSqlAlias: c.name,
          isPrimaryKey: c.is_primary_key === true,
          isForeignKey: DEMO.relationships.some(
            (r) => r.source_table_id === name && r.source_column === c.name,
          ),
        }) as unknown as ListedColumn,
    );
    return { ...entityTable(idOf(name), name, t.domain_id, columns), viewSql: t.view_sql ?? null };
  }),
  ...ENTITY_TERMS.map((t) => entityTable(hubOf(t.name), t.name, "entities")),
];
const RELS: Relationship[] = DEMO.relationships.map((r) =>
  rel(r.id, idOf(r.source_table_id), idOf(r.target_table_id), {
    alias: r.alias ?? null,
    cardinality: r.cardinality,
    sourceColumn: r.source_column,
    targetColumn: r.target_column,
    viaTableId: r.via_table === undefined ? null : idOf(r.via_table),
    viaSourceColumn: r.via_source_column ?? null,
    viaTargetColumn: r.via_target_column ?? null,
    viaTypeColumn: r.via_type_column ?? null,
    viaTypeValue: r.via_type_value ?? null,
  } as Partial<Relationship>),
);
const DOMAINS = [...DEMO.domains, { id: "entities", description: "" }] as Domain[];
const ENTITIES: EntityTables = {
  views: ENTITY_TERMS.map((t) => hubOf(t.name)),
  entities: ENTITY_TERMS.map((t) => ({
    name: t.name,
    definition: null,
    hub_table_id: hubOf(t.name),
    // As the server answers: the tables whose class is the entity's term or a kind of it.
    tables: plain
      .filter((p) => isKindOf(p.class_term, t.name))
      .map((p) => idOf(p.alias ?? p.table)),
    references: [],
  })),
};
const NAMES = ENTITIES.entities.map((e) => e.name);

type BB = { x1: number; x2: number; y1: number; y2: number };
/** The clear space round a top-level box: what the layout keeps between two domains. */
const CLEAR = 60;

/** Every box drawn at the top level, by its id: a domain's and an entity's, collapsed or expanded. */
function topLevel(cy: CyInstance): Map<string, BB> {
  const boxes = new Map<string, BB>();
  cy.nodes().forEach((n) => {
    if (n.data("parent") !== undefined || n.style("display") === "none") return;
    const at = n as unknown as { boundingBox(o: object): BB };
    boxes.set(n.id(), at.boundingBox({ includeLabels: true }));
  });
  return boxes;
}

/** Each pair of top-level boxes nearer each other than `gap`; 0, over each other. */
function pairsWithin(cy: CyInstance, gap: number): string[] {
  const boxes = [...topLevel(cy)];
  const room = gap - 0.01;
  const near = (a: BB, b: BB) =>
    a.x1 < b.x2 + room && b.x1 < a.x2 + room && a.y1 < b.y2 + room && b.y1 < a.y2 + room;
  return boxes.flatMap(([a, at], i) =>
    boxes
      .slice(i + 1)
      .filter(([, other]) => near(at, other))
      .map(([b]) => `${a} / ${b}`),
  );
}
function standsClear(cy: CyInstance, state: object): void {
  expect(pairsWithin(cy, 0), `overlaps, ${JSON.stringify(state)}`).toEqual([]);
  expect(pairsWithin(cy, CLEAR), `crowds, ${JSON.stringify(state)}`).toEqual([]);
}

/** Each line that passes behind a top-level box neither of its ends is in, named with the box. */
function linesBehind(cy: CyInstance): string[] {
  type Pt = { x: number; y: number };
  const top = (id: string) => (cy.getElementById(id).data("parent") as string | undefined) ?? id;
  const at = (id: string) => (cy.getElementById(id) as unknown as { position(): Pt }).position();
  // Liang-Barsky: whether some part of the segment from `a` to `b` is inside `box`.
  const meets = (a: Pt, b: Pt, box: BB) => {
    let from = 0;
    let to = 1;
    for (const [d, lo, hi] of [
      [b.x - a.x, box.x1 - a.x, box.x2 - a.x],
      [b.y - a.y, box.y1 - a.y, box.y2 - a.y],
    ]) {
      if (d === 0) {
        if (lo > 0 || hi < 0) return false;
        continue;
      }
      from = Math.max(from, Math.min(lo / d, hi / d));
      to = Math.min(to, Math.max(lo / d, hi / d));
    }
    return from < to;
  };
  const boxes = [...topLevel(cy)];
  const found: string[] = [];
  cy.edges(".pg-edge").forEach((e) => {
    const [source, target] = [e.data("source") as string, e.data("target") as string];
    const ends = [top(source), top(target)];
    if (ends[0] === ends[1]) return;
    for (const [id, box] of boxes)
      if (!ends.includes(id) && meets(at(source), at(target), box))
        found.push(`${e.data("label")} (${ends.join(" - ")}) behind ${id}`);
  });
  return found;
}

const draw = (
  shown: string[] | null,
  expanded: string[],
  collapsed: string[],
  options: Parameters<typeof layOutErd>[2],
  relationships = RELS,
) =>
  layOutErd(
    buildEntityElements({
      tables: TABLES,
      relationships,
      domains: DOMAINS,
      collapsedDomains: new Set(collapsed),
      hiddenDomains: new Set(
        shown === null ? [] : DEMO.domains.map((d) => d.id).filter((d) => !shown.includes(d)),
      ),
      columnDetail: "all",
      entities: ENTITIES,
      expanded: new Set(expanded),
    }),
    TABLES,
    options,
  );

const PANES = [1280 / 620, 1900 / 620, 0.8];
const STATES: [string, string[]][] = [
  ["every entity collapsed", []],
  ["pet expanded", ["pet"]],
  ["every entity expanded", NAMES],
];

describe("the standard demo's Entities view, laid out automatically", () => {
  for (const [filter, shown] of [
    ["no domain filter", null],
    ["pet-store and shelter", ["pet-store", "shelter"]],
  ] as [string, string[] | null][])
    for (const [state, expanded] of STATES)
      for (const columnDetail of ["none", "key", "all"] as const)
        it(`stands every entity clear of every domain and entity (${filter}, ${state}, ${columnDetail} columns)`, async () => {
          for (const aspectRatio of PANES) {
            const cy = await draw(shown, expanded, [], { columnDetail, gridSnap: 0, aspectRatio });
            expect([...topLevel(cy).keys()].sort()).toEqual(
              ["d:pet-store", "d:shelter", ...NAMES.map(entityNodeId)].sort(),
            );
            standsClear(cy, { aspectRatio });
          }
        });

  for (const [state, expanded] of STATES)
    it(`stands every entity clear of a collapsed domain (${state})`, async () => {
      for (const [shown, collapsed] of [
        [null, ["shelter"]],
        [null, ["pet-store", "shelter"]],
        [["pet-store"], ["pet-store"]],
      ] as [string[] | null, string[]][])
        for (const aspectRatio of PANES) {
          const options = { columnDetail: "key", gridSnap: 0, aspectRatio } as const;
          const cy = await draw(shown, expanded, collapsed, options);
          expect([...topLevel(cy).keys()]).toEqual(
            expect.arrayContaining([...collapsed.map((d) => `d:${d}`), ...NAMES.map(entityNodeId)]),
          );
          standsClear(cy, { shown, collapsed, aspectRatio });
        }
    });

  for (const [state, expanded] of STATES)
    it(`keeps the room its orphans take once shown (${state})`, async () => {
      for (const aspectRatio of PANES) {
        const options = {
          columnDetail: "key",
          gridSnap: 0,
          aspectRatio,
          showOrphans: false,
        } as const;
        const cy = await draw(null, expanded, [], options);
        cy.nodes().forEach((n) => {
          n.style("display", "element");
        });
        standsClear(cy, { aspectRatio });
      }
    });

  // The packing of domains, which knows no line, ran the lines of pet and shelter behind PET-STORE.
  for (const [state, expanded] of [...STATES, ["party expanded", ["party"]]] as typeof STATES)
    it(`runs no line behind a box it does not join (pet-store and shelter, ${state})`, async () => {
      for (const columnDetail of ["none", "key", "all"] as const)
        for (const aspectRatio of PANES) {
          const options = { columnDetail, gridSnap: 0, aspectRatio };
          const cy = await draw(["pet-store", "shelter"], expanded, [], options);
          expect(linesBehind(cy), JSON.stringify(options)).toEqual([]);
        }
    });

  // Here a row is a few pixels short of room for its middle box, which has to stay in the row.
  for (const [state, expanded, collapsed, columnDetail] of [
    ["shelter collapsed", [], "shelter", "all"],
    ["party expanded, shelter collapsed", ["party"], "shelter", "all"],
    ["pet expanded, pet-store collapsed", ["pet"], "pet-store", "none"],
  ] as const)
    it(`runs no line behind a box it does not join (pet-store and shelter, ${state})`, async () => {
      const options = { columnDetail, gridSnap: 0, aspectRatio: 2 };
      const cy = await draw(["pet-store", "shelter"], [...expanded], [collapsed], options);
      standsClear(cy, options);
      expect(linesBehind(cy)).toEqual([]);
    });

  it("keeps it for domains holding nothing but orphans", async () => {
    const options = {
      columnDetail: "key",
      gridSnap: 0,
      aspectRatio: 2,
      showOrphans: false,
    } as const;
    const cy = await draw(null, ["pet"], [], options, []);
    // As the Orphans option shows them: the grids placed again, then drawn.
    const all = new Set<string>();
    cy.nodes(".pg-node").forEach((n) => {
      all.add(n.id());
    });
    placeIsolatedGrid(cy, all, new Map());
    cy.nodes(".pg-node").style("display", "element");
    standsClear(cy, options);
  });
});

describe("boxes moved apart to a clear space", () => {
  const box = (x1: number, y1: number, w = 100, h = 40): BB => ({ x1, x2: x1 + w, y1, y2: y1 + h });

  it("leaves boxes that stand clear where they are, at the gap itself too", () => {
    const still = { x: 0, y: 0 };
    expect(separateBoxes([box(0, 0), box(160, 0), box(20, 100)], 60)).toEqual([
      still,
      still,
      still,
    ]);
  });

  it("shares the move between the two, along the way that takes less", () => {
    expect(separateBoxes([box(0, 0), box(140, 10)], 60)).toEqual([
      { x: -10, y: 0 },
      { x: 10, y: 0 },
    ]);
    expect(separateBoxes([box(10, 90), box(0, 0)], 60)).toEqual([
      { x: 0, y: 5 },
      { x: 0, y: -5 },
    ]);
  });

  it("widens a row that is a little short of room, and keeps it a row in its order", () => {
    // The middle box is 5 short of room: it is not put under the others.
    const row = [box(13, 0), box(173, 0, 66), box(294, 0, 260)];
    const moves = separateBoxes(row, 60);
    expect(moves.map((m) => m.y)).toEqual([0, 0, 0]);
    expect(Math.max(...moves.map((m) => Math.abs(m.x)))).toBeLessThanOrEqual(5);
  });

  it("parts boxes standing in one place", () => {
    const [a, b] = separateBoxes([box(0, 0), box(0, 0)], 60);
    expect(Math.abs(a.y - b.y)).toBe(100);
  });
});

describe("lines cleared from behind boxes", () => {
  const box = (x1: number, y1: number, w = 100, h = 40): BB => ({ x1, x2: x1 + w, y1, y2: y1 + h });
  const middle = (b: BB) => ({ x: (b.x1 + b.x2) / 2, y: (b.y1 + b.y2) / 2 });
  const line = (boxes: BB[], from: number, to: number) => ({
    from,
    to,
    a: middle(boxes[from]),
    b: middle(boxes[to]),
  });
  const still = { x: 0, y: 0 };

  it("moves no box while no line runs behind one", () => {
    const boxes = [box(0, 0), box(300, 0), box(150, 200)];
    const lines = [line(boxes, 0, 1), line(boxes, 0, 2), line(boxes, 1, 2)];
    expect(clearLines(boxes, lines, 60)).toEqual([still, still, still]);
  });

  it("moves a box the little it takes when a line cuts its corner", () => {
    // The line at y = 20 passes 5 inside the top of the middle box.
    const boxes = [box(0, 0), box(200, 15), box(400, 0)];
    const moves = clearLines(boxes, [line(boxes, 0, 2)], 60);
    expect(moves[0]).toEqual(still);
    expect(moves[2]).toEqual(still);
    expect(moves[1].x).toBe(0);
    expect(moves[1].y).toBeCloseTo(17);
  });

  it("keeps the boxes the gap apart", () => {
    // The way out of the line is taken by the box below, which gives way in turn.
    const boxes = [box(0, 0), box(200, 15), box(400, 0), box(200, 115)];
    const moves = clearLines(boxes, [line(boxes, 0, 2)], 60);
    const at = boxes.map((b, i) => box(b.x1 + moves[i].x, b.y1 + moves[i].y));
    separateBoxes(at, 60).forEach((m) => expect(Math.abs(m.x) + Math.abs(m.y)).toBeLessThan(1e-3));
    const y = (i: number) => (at[i].y1 + at[i].y2) / 2;
    const lineAtMiddle = (y(0) + y(2)) / 2;
    expect(at[1].y1 >= lineAtMiddle || at[1].y2 <= lineAtMiddle).toBe(true);
  });

  it("moves no box farther than past the one in the way", () => {
    // The demo's domains and entities, expanded, with a few tables more (maintainer, 2026-12-30: the
    // domains stood a screen apart). A line nearly level with a box's side was cleared by moving an
    // end hundreds of thousands of pixels away.
    const boxes = [
      [225.75, 240.25, 553.25, 487.25],
      [122.25, 472.75, 515.75, 646.75],
      [254.7, 38.25, 364.25, 176.75],
      [19.25, 276.5, 309.25, 339.5],
    ].map(([x1, y1, x2, y2]) => ({ x1, y1, x2, y2 }));
    const lines = [
      [1, 2, 312.5, 504, 312.75, 145.25],
      [2, 0, 306.2, 69.75, 393, 271.5],
      [0, 2, 393, 271.5, 306.2, 69.75],
      [2, 3, 306.2, 69.75, 156.25, 308],
      [3, 2, 70.75, 308, 306.2, 69.75],
      [3, 2, 70.75, 308, 306.2, 69.75],
      [2, 1, 306.2, 69.75, 456, 504],
      [1, 3, 186, 504, 249.75, 308],
    ].map(([from, to, ax, ay, bx, by]) => ({ from, to, a: { x: ax, y: ay }, b: { x: bx, y: by } }));
    const wide = (at: BB[]) => Math.max(...at.map((b) => b.x2)) - Math.min(...at.map((b) => b.x1));
    const high = (at: BB[]) => Math.max(...at.map((b) => b.y2)) - Math.min(...at.map((b) => b.y1));
    const moves = clearLines(boxes, lines, 60);
    const at = boxes.map((b, i) => ({
      x1: b.x1 + moves[i].x,
      x2: b.x2 + moves[i].x,
      y1: b.y1 + moves[i].y,
      y2: b.y2 + moves[i].y,
    }));
    expect(wide(at)).toBeLessThan(2 * wide(boxes));
    expect(high(at)).toBeLessThan(2 * high(boxes));
  });

  it("ends where the lines cannot all be drawn clear", () => {
    // Every box joined to every other: more than a plane holds uncrossed.
    const boxes = Array.from({ length: 12 }, (_, i) => box((i % 4) * 160, Math.floor(i / 4) * 100));
    const lines = boxes.flatMap((_, i) =>
      boxes.slice(i + 1).map((__, j) => line(boxes, i, i + 1 + j)),
    );
    expect(clearLines(boxes, lines, 60)).toHaveLength(12);
  });
});
