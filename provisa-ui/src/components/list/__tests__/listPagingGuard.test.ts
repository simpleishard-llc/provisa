// Copyright (c) 2026 Kenneth Stott
// Canary: 2a3d7b65-7711-4b0b-b09c-0d4af5bbed30
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2367: every list draws one page of rows through the one shared list paging. A file that
// builds a list from `useListSortGroup`, `useListPage` or `ListItems` must draw the shared `ListPager` with it,
// and a list is never paged by a page's own state or slice of `items`.

import { readFileSync, readdirSync, statSync } from "node:fs";
import { join, relative } from "node:path";
import { describe, expect, it } from "vitest";

const SRC = join(__dirname, "..", "..", "..");

function files(dir: string): string[] {
  return readdirSync(dir).flatMap((name) => {
    const path = join(dir, name);
    if (statSync(path).isDirectory()) return name === "node_modules" ? [] : files(path);
    return /\.tsx?$/.test(name) && !/\.test\.tsx?$/.test(name) ? [path] : [];
  });
}

const sources = files(SRC).map((path) => ({
  rel: relative(SRC, path),
  text: readFileSync(path, "utf8"),
}));

// The shared list parts themselves.
const LIST_PARTS = new Set([
  "components/list/ListTable.tsx",
  "components/list/SortGroupTable.tsx",
  "components/list/useListSortGroup.ts",
]);

describe("REQ-2367 every list pages through the shared list paging", () => {
  const listFiles = sources.filter(
    (s) =>
      !LIST_PARTS.has(s.rel) && /\b(useListSortGroup\(|useListPage\(|<ListItems\b)/.test(s.text),
  );

  it("finds the list files", () => {
    expect(listFiles.length).toBeGreaterThan(20);
  });

  it.each(listFiles.map((s) => [s.rel, s.text]))("%s draws the shared ListPager", (_rel, text) => {
    expect(text).toContain("<ListPager");
  });

  it("no list is handed a page cut by its own page", () => {
    const own = sources.filter(
      (s) =>
        /\b(useListSortGroup\(|<ListItems\b)/.test(s.text) &&
        /\bitems=\{pageItems\(|[sS]ortGroup\.items\.(slice|map)\(|\bsort\.items\.(slice|map)\(/.test(
          s.text,
        ),
    );
    expect(own.map((s) => s.rel).filter((r) => !LIST_PARTS.has(r))).toEqual([]);
  });

  it("no list page keeps its own page size or Pagination", () => {
    const own = sources.filter(
      (s) =>
        !LIST_PARTS.has(s.rel) && /<Pagination\b/.test(s.text) && /useListSortGroup\(/.test(s.text),
    );
    expect(own.map((s) => s.rel)).toEqual([]);
  });
});
