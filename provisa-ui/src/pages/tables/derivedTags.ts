// Copyright (c) 2026 Kenneth Stott
// Canary: a7e4b0d3-2c96-4f18-b35d-60c1f98e7a42
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1443 (amended 2026-12-25): the tags of the Tables and Views lists. The server computes each
// table's derived ones (`derivedTags`); the rest are assigned. The list's search finds a row by
// `tag:NAME` for each, and the tag menu (DerivedTagFilter.tsx) writes those items into the filter box:
// it narrows nothing itself.

import { searchItems, type SearchItem } from "../../lib/searchItems";
import {
  isTechnicalThroughDomain,
  type RegisteredTable,
  type TagAssignment,
  type TechnicalScope,
} from "../../types/admin";

/** The derived tags in the order the menu offers them. */
export const DERIVED_TAGS = [
  "fact",
  "dimension",
  "data_quality",
  "entity_links",
  "library",
  "parameterized",
] as const;

/** The tag of a table a read must give a parameter (amended 2026-12-24). */
export const PARAMETERIZED_TAG = "parameterized";

/** The tags of the views Provisa generates for a domain. */
export const GENERATED_TAGS = ["entity_links", "library"] as const;

/** The menu's choice that leaves the generated views out. */
export const NOT_GENERATED = "not_generated";

type Tagged = Pick<RegisteredTable, "derivedTags">;

/** The tags saying Provisa generated the table. */
export const generatedTagsOf = (table: Tagged) =>
  GENERATED_TAGS.filter((tag) => table.derivedTags.includes(tag));

/** Whether the server tagged the table as one a read must give a parameter. */
export const requiresParameters = (table: Tagged) => table.derivedTags.includes(PARAMETERIZED_TAG);

type Carrier = Pick<RegisteredTable, "id" | "domainId" | "derivedTags" | "columns">;

/** Reads every tag a table's row carries: the derived, those assigned to it or to a column of it,
 *  technical through its domain (REQ-1375) and pii on a column, its term's included (REQ-2145). */
export function tagReader(
  assignments: readonly TagAssignment[],
  technicalScope: TechnicalScope,
): (table: Carrier) => string[] {
  const assigned = new Map<number, string[]>();
  for (const a of assignments) {
    if ((a.objectType !== "table" && a.objectType !== "column") || a.tableId == null) continue;
    assigned.set(a.tableId, [...(assigned.get(a.tableId) ?? []), a.tagId]);
  }
  return (table) => [
    ...new Set([
      ...table.derivedTags,
      ...(assigned.get(table.id) ?? []),
      ...(isTechnicalThroughDomain(technicalScope, table.domainId, table.id) ? ["technical"] : []),
      ...(table.columns.some((c) => c.isPii) ? ["pii"] : []),
    ]),
  ];
}

/** The text a row is searched by for a tag it carries. */
export const tagText = (tag: string) => `tag:${tag}`;

/** The menu's choices over the tags of each table listed: the derived ones carried, the assigned
 *  ones by name, and Not generated where a table was generated. */
export function tagChoices(tagsOfTables: readonly (readonly string[])[]): string[] {
  const carried = new Set(tagsOfTables.flat());
  const derived: readonly string[] = DERIVED_TAGS;
  return [
    ...derived.filter((tag) => carried.has(tag)),
    ...[...carried].filter((tag) => !derived.includes(tag)).sort((a, b) => a.localeCompare(b)),
    ...(GENERATED_TAGS.some((tag) => carried.has(tag)) ? [NOT_GENERATED] : []),
  ];
}

/** The search items a choice stands for, as the box spells them. */
const itemsOf = (choice: string): string[] =>
  choice === NOT_GENERATED
    ? GENERATED_TAGS.map((tag) => `-${tagText(tag)}`)
    : // A tag's parameter may hold a space or a parenthesis: quoted, it stays one item.
      [/[\s()]/.test(choice) ? `"${tagText(choice)}"` : tagText(choice)];

// The pieces of a search, split as lib/searchItems.ts splits it, with their places in the text.
const PIECE = /-?"[^"]*"|-?\(|\)|[^\s()]+/g;
const piecesOf = (search: string) =>
  [...search.matchAll(PIECE)].map((m) => ({
    raw: m[0],
    start: m.index,
    end: m.index + m[0].length,
  }));

/** The one item `raw` reads as; undefined for a parenthesis, an `or` and a stray mark. */
const itemOf = (raw: string) => searchItems(raw)[0]?.[0] as SearchItem | undefined;

function same(raw: string, item: string): boolean {
  const a = itemOf(raw);
  const b = itemOf(item);
  return a !== undefined && a.text === b?.text && a.excluded === b.excluded;
}

const holdsItem = (search: string, item: string) =>
  piecesOf(search).some((piece) => same(piece.raw, item));

/** Whether the box's text holds the choice. */
export const holdsChoice = (search: string, choice: string) =>
  itemsOf(choice).every((item) => holdsItem(search, item));

const isOr = (raw: string | undefined) => raw?.toLowerCase() === "or";

/** `search` without `item`, wherever it stands; an `or` that joined it to another item goes too. */
function without(search: string, item: string): string {
  const pieces = piecesOf(search);
  const at = pieces.findIndex((piece) => same(piece.raw, item));
  if (at === -1) return search;
  const from = isOr(pieces[at - 1]?.raw) ? at - 1 : at;
  const to = from === at && isOr(pieces[at + 1]?.raw) ? at + 1 : at;
  const before = search.slice(0, pieces[from].start).trimEnd();
  const after = search.slice(pieces[to].end).trimStart();
  const joint = before === "" || after === "" || before.endsWith("(") || after.startsWith(")");
  return without(before + (joint ? "" : " ") + after, item);
}

/** The box's text once the choice is made: its items added, or taken out where the box holds it. */
export function chooseTag(search: string, choice: string): string {
  const items = itemsOf(choice);
  if (holdsChoice(search, choice)) return items.reduce(without, search);
  return [search.trim(), ...items.filter((item) => !holdsItem(search, item))]
    .filter((part) => part !== "")
    .join(" ");
}
