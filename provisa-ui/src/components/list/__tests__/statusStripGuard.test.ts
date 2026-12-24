// Copyright (c) 2026 Kenneth Stott
// Canary: 6f2c9e41-3b7d-4a85-9e10-c4d8a2b75f39
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277 (amended 2026-12-20, A LIST'S STATUS COUNTS): every list whose rows show a status (a
// status badge or column, a withdrawn mark) draws the shared CountStrip with its status chips. A
// list is a standard list (ListTable, SortGroupTable, ListItems) or a paged list of rows
// (`.paged.map(`); a status drawn after the list starts is the rows' status, one drawn before it
// is the object's own (a detail's head). The strip is drawn by the list's file, or by a component
// it draws that draws the strip and no list of its own (a list's strip, as one of its own file). No
// file is exempt.

import { readFileSync, readdirSync, statSync } from "node:fs";
import { join, relative } from "node:path";
import { describe, expect, it } from "vitest";
import { SRC, drawnChildren } from "../../__tests__/appRoutes";

/** Lists whose rows show a status and draw no status strip. Empty, and it stays empty. */
const EXEMPT: ReadonlySet<string> = new Set([]);

const LIST = /<(ListTable|SortGroupTable|ListItems)\b|\.paged\.map\(/;
/** A row's status: a status badge (StatusBadge, TermStatusBadge, ProductStatusBadge...), a term
 *  list's badges (its deprecated and retired marks) or its row (TermRow), or a withdrawn mark. */
const STATUS = /<[A-Za-z]*StatusBadge\b|<TermListBadges\b|<TermRow\b|[wW]ithdrawn\)?\s*&&/g;
/** A CountStrip element, up to its end. */
const STRIP = /<CountStrip\b[\s\S]*?\/>/g;

const read = (file: string) => readFileSync(file, "utf8");

function sources(dir: string): string[] {
  return readdirSync(dir).flatMap((name) => {
    const path = join(dir, name);
    if (statSync(path).isDirectory())
      return name === "__tests__" || name === "node_modules" ? [] : sources(path);
    return /\.tsx$/.test(name) && !/\.test\.tsx$/.test(name) ? [path] : [];
  });
}

/** Whether `text` draws a list whose rows show a status. */
export function listShowsStatus(text: string): boolean {
  const list = LIST.exec(text);
  if (list === null) return false;
  return [...text.matchAll(STATUS)].some((m) => m.index > list.index);
}

/** Whether `text` draws a CountStrip with status chips. */
export function drawsStatusStrip(text: string): boolean {
  return [...text.matchAll(STRIP)].some((m) => /\bstatus=\{/.test(m[0]));
}

/** Whether `file`, or a strip component it draws (one that draws no list), draws the status strip. */
function fileDrawsStatusStrip(file: string): boolean {
  if (drawsStatusStrip(read(file))) return true;
  return drawnChildren(file).some((child) => {
    const text = read(child);
    return !LIST.test(text) && drawsStatusStrip(text);
  });
}

/** The files that draw a list whose rows show a status; the shared list parts are not lists. */
function statusLists(): string[] {
  return sources(SRC)
    .map((file) => relative(SRC, file))
    .filter((file) => !file.startsWith("components/list/"))
    .filter((file) => listShowsStatus(read(join(SRC, file))))
    .sort();
}

describe("the rule itself", () => {
  it("takes a status drawn in a list's rows, not one drawn before the list", () => {
    expect(listShowsStatus(`<ListTable>{s.withdrawn && (<Badge />)}</ListTable>`)).toBe(true);
    expect(listShowsStatus(`<ListTable>{(t.withdrawn || t.sourceWithdrawn) && (`)).toBe(true);
    expect(listShowsStatus(`<ListItems render={(d) => <StatusBadge status={d.status} />}`)).toBe(
      true,
    );
    expect(listShowsStatus(`list.paged.map((x) => <TermListBadges term={x} />)`)).toBe(true);
    expect(listShowsStatus(`<TermStatusBadge status={s} />\n<SortGroupTable rows={r} />`)).toBe(
      false,
    );
    expect(listShowsStatus(`<ListTable>{d.title}</ListTable>`)).toBe(false);
  });

  it("takes a strip with status chips, not a total alone", () => {
    expect(drawsStatusStrip(`<CountStrip items={x} status={{ of }} testId="a" />`)).toBe(true);
    expect(drawsStatusStrip(`<CountStrip items={x} testId="a" />`)).toBe(false);
    expect(drawsStatusStrip(`<ListTable />`)).toBe(false);
  });
});

describe("REQ-2277: every list with a status draws the status strip", () => {
  const lists = statusLists();

  it("finds the lists with a status", () => {
    for (const file of [
      "pages/SourcesPage.tsx",
      "pages/TablesPage.tsx",
      "pages/library/LibraryPage.tsx",
      "components/admin/GlossaryTab.tsx",
    ])
      expect(lists).toContain(file);
  });

  it.each(lists.filter((f) => !EXEMPT.has(f)))("%s draws CountStrip with its statuses", (file) => {
    expect(fileDrawsStatusStrip(join(SRC, file))).toBe(true);
  });

  it("exempts no list", () => {
    expect([...EXEMPT]).toEqual([]);
  });
});
