// Copyright (c) 2026 Kenneth Stott
// Canary: 5d0f7c1e-83ab-4e69-9b52-e41c7a06d3f8
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1443 (amended 2026-12-25): the tag menu's choices as text in the filter box, and the tags a
// row is searched by.

import { describe, expect, it } from "vitest";
import { matchesQuery } from "../../../lib/searchItems";
import type { RegisteredTable, TagAssignment } from "../../../types/admin";
import {
  chooseTag,
  holdsChoice,
  NOT_GENERATED,
  tagChoices,
  tagReader,
  tagText,
} from "../derivedTags";

describe("chooseTag", () => {
  it.each([
    ["", "parameterized", "tag:parameterized"],
    ["orders", "fact", "orders tag:fact"],
    ["orders -tag:library", NOT_GENERATED, "orders -tag:library -tag:entity_links"],
    ["", "entity:big customer", '"tag:entity:big customer"'],
  ])("adds to %j the choice %s: %j", (search, choice, after) => {
    expect(holdsChoice(search, choice)).toBe(false);
    expect(chooseTag(search, choice)).toBe(after);
    expect(holdsChoice(after, choice)).toBe(true);
  });

  it.each([
    ["orders tag:fact pets", "fact", "orders pets"],
    ["TAG:Fact", "fact", ""],
    ["a or tag:fact or b", "fact", "a or b"],
    ["tag:fact or a b", "fact", "a b"],
    ["a or tag:fact b", "fact", "a b"],
    ["(tag:fact or tag:dimension) x", "fact", "(tag:dimension) x"],
    ["tag:fact tag:fact", "fact", ""],
    ['"two  words" "tag:entity:big customer"', "entity:big customer", '"two  words"'],
    ["-tag:entity_links x -tag:library", NOT_GENERATED, "x"],
  ])("takes out of %j the choice %s: %j", (search, choice, after) => {
    expect(holdsChoice(search, choice)).toBe(true);
    expect(chooseTag(search, choice)).toBe(after);
  });

  it("reads a phrase, a longer name and an exclusion as other items", () => {
    for (const search of ['"a tag:fact"', "tag:facts", "-tag:fact"])
      expect(holdsChoice(search, "fact")).toBe(false);
    expect(holdsChoice("-tag:library", NOT_GENERATED)).toBe(false);
  });
});

describe("a table's tags", () => {
  const table = (id: number, over: Partial<RegisteredTable> = {}) =>
    ({
      id,
      domainId: "sales",
      derivedTags: [],
      columns: [],
      ...over,
    }) as unknown as RegisteredTable;
  const on = (tagId: string, over: Partial<TagAssignment>): TagAssignment => ({
    tagId,
    objectType: "table",
    ...over,
  });
  const read = tagReader(
    [
      on("fact", { tableId: 1 }),
      on("deprecated", { tableId: 1 }),
      on("pii", { objectType: "column", tableId: 2, columnName: "email" }),
      on("gold", { objectType: "source", sourceId: "pg" }),
    ],
    { domains: ["tech"], builtInDomains: [], removedTableIds: [5] },
  );

  it("are its derived ones, those assigned to it and its columns, and those it has through others", () => {
    expect(read(table(1, { derivedTags: ["fact"] }))).toEqual(["fact", "deprecated"]);
    expect(read(table(2))).toEqual(["pii"]);
    const viaTerm = [{ isPii: true }] as unknown as RegisteredTable["columns"];
    expect(read(table(3, { columns: viaTerm }))).toEqual(["pii"]);
    expect(read(table(4, { domainId: "tech" }))).toEqual(["technical"]);
    expect(read(table(5, { domainId: "tech" }))).toEqual([]);
    expect(matchesQuery(read(table(2)).map(tagText), "tag:pii -tag:fact")).toBe(true);
  });

  it("are what the menu offers, Not generated only beside a generated table", () => {
    expect(tagChoices([["pii", "library"], ["fact"], ["deprecated", "fact"]])).toEqual([
      "fact",
      "library",
      "deprecated",
      "pii",
      NOT_GENERATED,
    ]);
    expect(tagChoices([["pii"], []])).toEqual(["pii"]);
  });
});
