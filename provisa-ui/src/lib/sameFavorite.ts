// Copyright (c) 2026 Kenneth Stott
// Canary: 7688d6b7-3b55-4bdb-878e-c572b3701792
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2425: whether a favorite keeps what is on the screen. The server keeps an item once by the same
// rule (provisa/core/repositories/favorite.py, `_alike`).

import type { Favorite, FavoriteTarget } from "../api/favorites";

type Entry = Record<string, unknown>;

const PLACE_IDS = ["tableId", "domainId", "name"];
/** A box's place and size, equal within a pixel: a diagram put back is drawn to within that. */
const PLACE_AXES = ["x", "y", "w", "h"];

const isEntry = (v: unknown): v is Entry =>
  typeof v === "object" && v !== null && !Array.isArray(v);

/** Whether two parts of a diagram's state show the same. The order of a list says nothing. */
export function alike(a: unknown, b: unknown, key = ""): boolean {
  if (Array.isArray(a) && Array.isArray(b)) {
    // A table added or withdrawn since, and not drawn, changes nothing that shows.
    const shows = (side: unknown[]) =>
      key === "notDrawn" ? (side as Entry[]).filter((t) => t.selected) : side;
    const [left, right] = [shows(a), shows(b)];
    const first = left[0] ?? right[0];
    if (!isEntry(first)) {
      const [x, y] = [new Set(left), new Set(right)];
      return x.size === y.size && [...x].every((v) => y.has(v));
    }
    const id = PLACE_IDS.find((k) => k in first)!;
    const named = (side: unknown[]) =>
      Object.fromEntries((side as Entry[]).map((e) => [String(e[id]), e]));
    return alike(named(left), named(right));
  }
  if (isEntry(a) && isEntry(b)) {
    const keys = Object.keys(a);
    return (
      keys.length === Object.keys(b).length && keys.every((k) => k in b && alike(a[k], b[k], k))
    );
  }
  if (PLACE_AXES.includes(key) && typeof a === "number" && typeof b === "number")
    return Math.abs(a - b) <= 1;
  return a === b;
}

/** The favorites of `held` that keep `target`. One kept twice before the server kept each once is
 *  there twice. `states` are the diagrams' own, by favorite id. */
export function keeping(
  held: Favorite[],
  target: FavoriteTarget,
  states: ReadonlyMap<number, unknown>,
): Favorite[] {
  return held.filter((f) => {
    if (f.kind !== target.kind) return false;
    if (target.kind === "query")
      return f.language === target.language && f.text?.trim() === target.text.trim();
    if (f.objectId !== target.objectId) return false;
    return target.kind !== "diagram" || alike(states.get(f.id), target.state);
  });
}
