// Copyright (c) 2026 Kenneth Stott
// Canary: f6db17ac-960c-4b5f-bad5-ed0fc8c83868
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2425: what counts as the same diagram, by the rule the server keeps one by
// (tests/unit/test_favorites.py, test_a_diagram_that_shows_the_same_is_kept_once).

import { describe, expect, it } from "vitest";
import { alike } from "../sameFavorite";

const table = (tableId: number, x: number | null, selected = true) => ({
  tableId,
  selected,
  x,
  y: 20,
});
const state = (changed: object = {}) => ({
  options: { gridSnap: 1, attraction: 1.5 },
  tables: [table(1, 10), table(2, 30)],
  notDrawn: [] as object[],
  panel: { kind: "table", id: "1" } as object | null,
  tickedDomains: ["sales", "hr"],
  domains: null as string[] | null,
  ...changed,
});

describe("alike", () => {
  it.each([
    [
      "the order of a list",
      { tables: [table(2, 30), table(1, 10)], tickedDomains: ["hr", "sales"] },
    ],
    ["a place within a pixel", { tables: [table(1, 10.6), table(2, 29.2)] }],
    ["a table added since and not drawn", { notDrawn: [{ tableId: 9, selected: false }] }],
  ])("takes %s for the same", (_what, changed) => {
    expect(alike(state(), state(changed))).toBe(true);
    expect(alike(state(changed), state())).toBe(true);
  });

  it.each([
    ["a box moved", { tables: [table(1, 14), table(2, 30)] }],
    ["a box with no place", { tables: [table(1, null), table(2, 30)] }],
    ["a table fewer", { tables: [table(1, 10)] }],
    ["another table focused", { notDrawn: [{ tableId: 9, selected: true }] }],
    ["a setting within one of it", { options: { gridSnap: 1, attraction: 1 } }],
    ["no panel", { panel: null }],
    ["another tick", { tickedDomains: ["sales"] }],
    ["no domain for every domain", { domains: [] }],
  ])("tells %s apart", (_what, changed) => {
    expect(alike(state(), state(changed))).toBe(false);
    expect(alike(state(changed), state())).toBe(false);
  });
});
