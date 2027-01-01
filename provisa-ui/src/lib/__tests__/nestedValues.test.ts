// Copyright (c) 2026 Kenneth Stott
// Canary: 4d703055-242e-4e0c-9f75-3930ce82cba6
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2427: nested values as columns, subtables and file rows.

import { describe, expect, it } from "vitest";
import { flatRowCount, flatRows, labelIn, listTable, nestedTable } from "../nestedValues";

const LION = {
  id: 5,
  pet: {
    inquiries: [
      { id: 18, status: "open", user: { name: "David Kim" } },
      { id: 19, status: "pending", user: { name: "Frank Lee" } },
    ],
  },
  species: "lion",
};

describe("nested values as a table", () => {
  it("makes a record's fields columns in its place, and keeps a list whole", () => {
    const table = nestedTable(["id", "pet", "species"], [LION]);
    expect(table.columns).toEqual(["id", "pet.inquiries", "species"]);
    expect([...table.lists]).toEqual(["pet.inquiries"]);
    expect(table.rows[0]["pet.inquiries"]).toHaveLength(2);
  });

  it("reads JSON that arrives as text the same, and leaves other text as it is", () => {
    const text = nestedTable(["pet", "note"], [{ pet: JSON.stringify(LION.pet), note: "{a}" }]);
    expect(text.columns).toEqual(["pet.inquiries", "note"]);
    expect(text.rows[0].note).toBe("{a}");
  });

  it("keeps a column for its values that are no record, beside the fields of those that are", () => {
    const { columns, rows } = nestedTable(["v"], [{ v: null }, { v: { a: 1 } }, { v: "plain" }]);
    expect(columns).toEqual(["v", "v.a"]);
    expect(rows).toEqual([{ v: null }, { "v.a": 1 }, { v: "plain" }]);
    expect(nestedTable(["v"], [{ v: null }, { v: { a: 1 } }]).columns).toEqual(["v.a"]);
    expect(nestedTable(["v"], [{ v: {} }]).columns).toEqual(["v"]);
  });

  it("makes a list a table of its own, plain items one column of its name", () => {
    const table = listTable("pet.inquiries", LION.pet.inquiries);
    expect(table.columns.map((c) => labelIn("pet.inquiries", c))).toEqual([
      "id",
      "status",
      "user.name",
    ]);
    const tags = listTable("pet.tags", ["big", "loud"]);
    expect(tags.columns.map((c) => labelIn("pet.tags", c))).toEqual(["tags"]);
    expect(tags.rows.map((r) => r["pet.tags"])).toEqual(["big", "loud"]);
  });
});

describe("nested values as file rows", () => {
  it("writes a row per item with the rest repeated, and a row for an empty list", () => {
    const table = nestedTable(["id", "pet", "species"], [LION, { ...LION, id: 6, pet: null }]);
    const flat = flatRows(table);
    expect(flat.columns).toEqual([
      "id",
      "pet.inquiries.id",
      "pet.inquiries.status",
      "pet.inquiries.user.name",
      "species",
    ]);
    expect(flat.rows.map((r) => [r.id, r["pet.inquiries.id"], r.species])).toEqual([
      [5, 18, "lion"],
      [5, 19, "lion"],
      [6, undefined, "lion"],
    ]);
    expect(flatRowCount(table)).toBe(3);
  });

  it("writes lists inside lists, and every combination of two lists", () => {
    const rows = [
      {
        a: [
          { n: 1, b: ["x", "y"] },
          { n: 2, b: [] },
        ],
        c: [7, 8],
      },
    ];
    const table = nestedTable(["a", "c"], rows);
    const flat = flatRows(table);
    expect(flat.columns).toEqual(["a.n", "a.b", "c"]);
    expect(flat.rows.map((r) => [r["a.n"], r["a.b"], r.c])).toEqual([
      [1, "x", 7],
      [1, "x", 8],
      [1, "y", 7],
      [1, "y", 8],
      [2, undefined, 7],
      [2, undefined, 8],
    ]);
    expect(flatRowCount(table)).toBe(flat.rows.length);
  });
});
