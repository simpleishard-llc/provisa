// Copyright (c) 2026 Kenneth Stott
// Canary: 6d0f4b1e-93c7-4a58-8e2b-51f7c0a9d364
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2506: a route between tables on the SQL page's Canvas: which of its tables are drawn
// already, whether all of it is, and where its new tables go. The route itself is the server's.

import type { SqlCanvasModel, TableRoute } from "../../api/admin";

export interface Point {
  x: number;
  y: number;
}
export interface Box extends Point {
  w: number;
  h: number;
}

/** Whether the route is one chain of tables, each joined to the next. */
export function isChain(route: TableRoute): boolean {
  return route.steps.every((s, i) => s.from === i && s.to === i + 1);
}

/** Per table of the route, the alias the Canvas draws it under, or null for one to be added: an
 * asked table is the card asked about (``asked``), one in between any other card of that table. */
export function drawnAliases(
  route: TableRoute,
  asked: readonly string[],
  drawn: SqlCanvasModel["tables"],
): (string | null)[] {
  return route.tables.map((tb) => {
    if (tb.asked !== null) return asked[tb.asked];
    const held = drawn.find((d) => d.tableId === tb.tableId && !asked.includes(d.alias));
    return held === undefined ? null : held.alias;
  });
}

/** Whether every table and join of the route is on the Canvas already. */
export function isOnCanvas(
  route: TableRoute,
  aliases: readonly (string | null)[],
  joins: SqlCanvasModel["joins"],
): boolean {
  const key = (a: string, ac: string, b: string, bc: string) =>
    [`${a}.${ac}`.toLowerCase(), `${b}.${bc}`.toLowerCase()].sort().join("=");
  const held = new Set(joins.map((j) => key(j.fromAlias, j.fromColumn, j.toAlias, j.toColumn)));
  return route.steps.every((s) => {
    const a = aliases[s.from];
    const b = aliases[s.to];
    if (a === null || b === null) return false;
    return s.fromColumns.every((c, i) => held.has(key(a, c, b, s.toColumns[i])));
  });
}

const STEP = 20;
// Between two cards, room for the join type menu drawn at the middle of their line.
const PAD_X = 110;
const PAD_Y = 100;

/** The free spot nearest ``near`` for a card of ``size``, clear of every box of ``taken``. */
export function freeSpot(
  near: Point,
  size: { w: number; h: number },
  taken: readonly Box[],
  margin: number,
): Point {
  const clear = (x: number, y: number) =>
    taken.every(
      (b) =>
        x + size.w + PAD_X <= b.x ||
        b.x + b.w + PAD_X <= x ||
        y + size.h + PAD_Y <= b.y ||
        b.y + b.h + PAD_Y <= y,
    );
  // Below every card there is always room, so the nearest spot is no lower than that.
  const floor = Math.max(margin, near.y, ...taken.map((b) => b.y + b.h + PAD_Y));
  const right = Math.max(margin, near.x, ...taken.map((b) => b.x + b.w + PAD_X));
  let best = { x: Math.max(margin, near.x), y: floor };
  let least = Infinity;
  for (let x = margin; x < right + STEP; x += STEP) {
    for (let y = margin; y < floor + STEP; y += STEP) {
      const far = (x - near.x) ** 2 + (y - near.y) ** 2;
      if (far < least && clear(x, y)) {
        best = { x, y };
        least = far;
      }
    }
  }
  return best;
}

/** Where each table of the route sits: a drawn one where it is, a new one in the nearest free
 * spot to its place along the route (between the ends of a chain, amid the drawn tables else). */
export function placeRoute(
  route: TableRoute,
  drawn: readonly (Box | null)[],
  heights: readonly number[],
  width: number,
  others: readonly Box[],
  margin: number,
): Box[] {
  const known = drawn.filter((b) => b !== null);
  const first = drawn[0];
  const last = drawn[drawn.length - 1];
  const taken = [...others];
  return route.tables.map((_, i) => {
    const held = drawn[i];
    if (held !== null) return held;
    const along = i / (route.tables.length - 1);
    const near =
      isChain(route) && first && last
        ? { x: first.x + (last.x - first.x) * along, y: first.y + (last.y - first.y) * along }
        : {
            x: known.reduce((sum, b) => sum + b.x, 0) / known.length,
            y: known.reduce((sum, b) => sum + b.y, 0) / known.length,
          };
    const size = { w: width, h: heights[i] };
    const box = { ...freeSpot(near, size, taken, margin), ...size };
    taken.push(box);
    return box;
  });
}
