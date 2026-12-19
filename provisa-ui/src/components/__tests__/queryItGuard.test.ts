// Copyright (c) 2026 Kenneth Stott
// Canary: 2e19e93d-4a8d-43da-b84b-c9ae90bccf6e
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277 (amended 2026-12-19, QUERY IT OVERFLOW): one shared Query it component (QueryIt.tsx)
// draws an object's query links everywhere they appear, with the (...) overflow. This guard reads
// every component's source and fails a file that draws query links without it:
//   - only QueryIt.tsx draws a surface's glyph (queryGlyphs) as a link; a file that uses the glyphs
//     for something that is not a link stands below with its reason;
//   - no other file draws a query link icon (QueryLinkIcon); the files from before the rule stand
//     below and the list only shrinks;
//   - a file that shows the "Query it" heading, or a *QueryLinks component, renders the shared row
//     (QueryIt, QueryItLinks, or RelationshipQueryLinks, which is drawn by QueryItLinks).

import { describe, expect, it } from "vitest";
import { readFileSync, readdirSync, statSync } from "node:fs";
import { basename, join, relative, resolve } from "node:path";

const SRC = resolve(__dirname, "../..");
const SHARED = "components/QueryIt.tsx";

/** Files that use the surface glyphs for something other than a query link, and why. */
const GLYPHS_NOT_LINKS: Readonly<Record<string, string>> = {
  "pages/sql/ConvertToApiModal.tsx":
    "its tabs show the converted query text on each surface; they open nothing",
};

/** Files that still draw some query links of their own, from before the shared row; the list only
 * shrinks. Each draws its links with the shared QueryLinkIcon, without the (...) overflow. */
const NOT_YET_CONVERTED: Readonly<Record<string, string>> = {
  "pages/data-products/AccessSection.tsx":
    "a data product's output tables' GraphQL, SQL, JSON:API, REST and gRPC icons are built by " +
    "hand (lucide glyphs, its own example links); its relationships already use the shared row",
};

/** The elements that draw the shared row. */
const SHARED_ROW = /<(QueryIt|QueryItLinks|RelationshipQueryLinks)\b/;

function sourceFiles(dir: string): string[] {
  const out: string[] = [];
  for (const name of readdirSync(dir)) {
    const p = join(dir, name);
    if (statSync(p).isDirectory()) {
      if (name !== "__tests__" && name !== "node_modules" && name !== "test-utils")
        out.push(...sourceFiles(p));
    } else if (/\.tsx?$/.test(name) && !/\.(test|spec)\./.test(name) && !name.endsWith(".d.ts")) {
      out.push(relative(SRC, p));
    }
  }
  return out;
}

const FILES = sourceFiles(SRC).map((f) => [f, readFileSync(join(SRC, f), "utf8")] as const);

describe("the Query it row is drawn only by the shared component", () => {
  it("the shared component exists and overflows into a (...) menu through OverflowRow", () => {
    const shared = FILES.find(([f]) => f === SHARED);
    expect(shared, `${SHARED} is missing`).toBeDefined();
    expect(shared![1]).toMatch(/<OverflowRow\b/);
  });

  it("no other file draws a surface's glyph as a query link", () => {
    const offenders = FILES.filter(
      ([f, text]) =>
        f !== SHARED &&
        f !== "components/relationships/queryGlyphs.tsx" &&
        /from\s+["'][^"']*queryGlyphs["']/.test(text) &&
        !(f in GLYPHS_NOT_LINKS),
    ).map(([f]) => f);
    expect(offenders).toEqual([]);
  });

  it("every exemption still uses the glyphs (the list only shrinks)", () => {
    for (const f of Object.keys(GLYPHS_NOT_LINKS)) {
      const text = FILES.find(([g]) => g === f)?.[1] ?? "";
      expect(text, f).toMatch(/queryGlyphs/);
    }
  });

  it("a file showing the Query it heading, or a *QueryLinks component, renders the shared row", () => {
    const offenders = FILES.filter(
      ([f, text]) =>
        f !== SHARED &&
        (text.includes("relationshipRow.queryLinks.heading") ||
          /QueryLinks\.tsx$/.test(basename(f))) &&
        !SHARED_ROW.test(text),
    ).map(([f]) => f);
    expect(offenders).toEqual([]);
  });

  it("no other file draws a query link icon of its own", () => {
    const offenders = FILES.filter(
      ([f, text]) => f !== SHARED && /\bQueryLinkIcon\b/.test(text) && !(f in NOT_YET_CONVERTED),
    ).map(([f]) => f);
    expect(offenders).toEqual([]);
  });

  it("every file not yet converted still draws its own (the list only shrinks)", () => {
    for (const f of Object.keys(NOT_YET_CONVERTED)) {
      const text = FILES.find(([g]) => g === f)?.[1] ?? "";
      expect(text, f).toMatch(/\bQueryLinkIcon\b/);
    }
  });

  it("no file defines a query-link row of its own", () => {
    const offenders = FILES.filter(
      ([f, text]) =>
        f !== SHARED &&
        /export function (QuerySurfaceRow|QueryLinkRow|QueryLinkButton|QueryLinkIcon)\b/.test(text),
    ).map(([f]) => f);
    expect(offenders).toEqual([]);
  });
});
