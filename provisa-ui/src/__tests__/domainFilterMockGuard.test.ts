// Copyright (c) 2026 Kenneth Stott
// Canary: d7a26c23-d0a7-4c5f-a823-9c9b4ef622ab
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// A test's DomainFilterContext mock hands out one checkedDomains Set for every render, as the
// provider does (it keeps the Set in useState). A mock that builds a new Set inside useDomainFilter
// gives each render a new dependency: every effect keyed on it re-runs, and one whose answer
// re-renders the page runs without end (QueryPageStopQuery timed out at 60 s that way, UI Unit
// Tests run 50694648444). This guard reads every test file's mock of DomainFilterContext.

import { describe, it, expect } from "vitest";
import { readFileSync, readdirSync, statSync } from "node:fs";
import { join, relative, resolve } from "node:path";

const SRC = resolve(__dirname, "..");

function testFiles(dir: string): string[] {
  const out: string[] = [];
  for (const name of readdirSync(dir)) {
    const p = join(dir, name);
    if (statSync(p).isDirectory()) {
      if (name !== "node_modules") out.push(...testFiles(p));
    } else if (/\.test\.tsx?$/.test(name)) {
      out.push(p);
    }
  }
  return out;
}

/** The index just past the parenthesis that closes the one at ``open``. */
function closing(text: string, open: number): number {
  let depth = 0;
  for (let i = open; i < text.length; i++) {
    if (text[i] === "(") depth++;
    else if (text[i] === ")" && --depth === 0) return i + 1;
  }
  throw new Error(`unbalanced parenthesis at ${open}`);
}

/** The DomainFilterContext mocks in ``text`` whose useDomainFilter builds a new checkedDomains Set
 * on each call, by the line of the mock. */
function newSetPerRender(text: string): number[] {
  const lines: number[] = [];
  for (const mock of text.matchAll(/vi\.mock\(\s*"[^"]*DomainFilterContext"/g)) {
    const start = mock.index;
    const block = text.slice(start, closing(text, text.indexOf("(", start)));
    for (const hook of block.matchAll(/useDomainFilter\s*:\s*\(\)\s*=>\s*\(/g)) {
      const open = hook.index + hook[0].length - 1;
      const body = block.slice(open, closing(block, open));
      if (/checkedDomains\s*:\s*new Set\b/.test(body)) {
        lines.push(text.slice(0, start).split("\n").length);
      }
    }
  }
  return lines;
}

describe("a test's DomainFilterContext mock", () => {
  it("finds a new Set made inside useDomainFilter, and passes one Set held outside it", () => {
    const perRender =
      'vi.mock("../context/DomainFilterContext", () => ({\n' +
      "  useDomainFilter: () => ({ checkedDomains: new Set<string>() }),\n" +
      "}));\n";
    const held =
      "const checkedDomains = vi.hoisted(() => new Set<string>());\n" +
      'vi.mock("../context/DomainFilterContext", () => ({\n' +
      "  useDomainFilter: () => ({ checkedDomains }),\n" +
      "}));\n";
    expect(newSetPerRender(perRender)).toEqual([1]);
    expect(newSetPerRender(held)).toEqual([]);
  });

  it("hands out one checkedDomains Set for every render, as the provider does", () => {
    // This file's own examples above are text, not a mock.
    const found = testFiles(SRC)
      .filter((file) => file !== __filename)
      .flatMap((file) =>
        newSetPerRender(readFileSync(file, "utf8")).map((line) => `${relative(SRC, file)}:${line}`),
      );
    expect(found).toEqual([]);
  });
});
