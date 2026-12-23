// Copyright (c) 2026 Kenneth Stott
// Canary: 3e7a1c52-9d84-4b0f-a6e2-71c5f9d08b34
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277 (amended 2026-12-22, STATUS PILLS SHARE THE FILTER'S LINE): a list's count strip sits on
// the toolbar line of its filter box, never on a line of its own below it. The one way to draw it
// there is the shared FilterLine (list/FilterLine.tsx): its `filter` is the FilterInput and its
// `counts` the strip. Every <CountStrip> a file draws is in the `counts` of a FilterLine whose
// `filter` is a FilterInput. A strip component (one that draws the strip and no list or filter of
// its own, as TermStatusStrip) is held to the same rule where it is drawn. No file is exempt.

import { readFileSync, readdirSync, statSync } from "node:fs";
import { join, relative } from "node:path";
import ts from "typescript";
import { describe, expect, it } from "vitest";
import { SRC } from "../../__tests__/appRoutes";

const LIST = /<(ListTable|SortGroupTable|ListItems)\b|\.paged\.map\(/;
const FILTER = /<FilterInput\b/;
const STRIP = /<CountStrip\b/;

const read = (file: string) => readFileSync(file, "utf8");

function sources(dir: string): string[] {
  return readdirSync(dir).flatMap((name) => {
    const path = join(dir, name);
    if (statSync(path).isDirectory())
      return name === "__tests__" || name === "node_modules" ? [] : sources(path);
    return /\.tsx$/.test(name) && !/\.test\.tsx$/.test(name) ? [path] : [];
  });
}

const tagOf = (n: ts.JsxOpeningLikeElement) => n.tagName.getText();

/** The JSX element (opening or self-closing) a node is, if it is one. */
const opening = (n: ts.Node): ts.JsxOpeningLikeElement | null =>
  ts.isJsxElement(n) ? n.openingElement : ts.isJsxSelfClosingElement(n) ? n : null;

/** Whether `n` holds an element named `tag`. */
function holds(n: ts.Node, tag: string): boolean {
  const o = opening(n);
  if (o !== null && tagOf(o) === tag) return true;
  return ts.forEachChild(n, (c) => holds(c, tag) || undefined) ?? false;
}

/** Whether `n` sits in the `counts` of a FilterLine whose `filter` holds a FilterInput. */
function onFilterLine(n: ts.Node): boolean {
  for (let p = n.parent; p !== undefined; p = p.parent) {
    if (!ts.isJsxAttribute(p) || p.name.getText() !== "counts") continue;
    const line = p.parent.parent;
    if (!ts.isJsxOpeningElement(line) && !ts.isJsxSelfClosingElement(line)) continue;
    if (tagOf(line) !== "FilterLine") continue;
    const filter = line.attributes.properties.find(
      (a): a is ts.JsxAttribute => ts.isJsxAttribute(a) && a.name.getText() === "filter",
    );
    return filter?.initializer !== undefined && holds(filter.initializer, "FilterInput");
  }
  return false;
}

/** The lines of each element named one of `tags` that `text` draws off a filter line. */
export function offFilterLine(text: string, tags: ReadonlySet<string>): number[] {
  const sf = ts.createSourceFile("x.tsx", text, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX);
  const out: number[] = [];
  const visit = (n: ts.Node): void => {
    const o = opening(n);
    if (o !== null && tags.has(tagOf(o)) && !onFilterLine(n))
      out.push(sf.getLineAndCharacterOfPosition(n.getStart()).line + 1);
    ts.forEachChild(n, visit);
  };
  visit(sf);
  return out;
}

/** A strip component: a file that draws the strip and no list or filter box of its own. */
function stripComponents(files: readonly string[]): Map<string, string[]> {
  const out = new Map<string, string[]>();
  for (const file of files) {
    const text = read(file);
    if (!STRIP.test(text) || LIST.test(text) || FILTER.test(text)) continue;
    out.set(
      relative(SRC, file),
      [...text.matchAll(/export function ([A-Z]\w*)/g)].map((m) => m[1]),
    );
  }
  return out;
}

describe("the rule itself", () => {
  const tags = new Set(["CountStrip"]);
  it("takes a strip in a FilterLine's counts beside a FilterInput", () => {
    expect(
      offFilterLine(
        `<FilterLine filter={<FilterInput value={q} onChange={setQ} />} counts={<CountStrip items={x} testId="a" />} />`,
        tags,
      ),
    ).toEqual([]);
    expect(
      offFilterLine(
        `<FilterLine filter={<FilterInput value={q} onChange={setQ} />} counts={on && <CountStrip items={x} testId="a" />} />`,
        tags,
      ),
    ).toEqual([]);
  });

  it("refuses a strip drawn on a line of its own, or beside no filter box", () => {
    expect(
      offFilterLine(
        `<FilterInput value={q} onChange={setQ} />\n<CountStrip items={x} testId="a" />`,
        tags,
      ),
    ).toEqual([2]);
    expect(
      offFilterLine(
        `<FilterLine filter={<TextInput />} counts={<CountStrip items={x} testId="a" />} />`,
        tags,
      ),
    ).toEqual([1]);
    expect(offFilterLine(`<Group counts={<CountStrip items={x} testId="a" />} />`, tags)).toEqual([
      1,
    ]);
  });
});

describe("REQ-2277: every count strip sits on its filter box's line", () => {
  const files = sources(SRC).filter((f) => relative(SRC, f) !== "components/list/CountStrip.tsx");
  const strips = stripComponents(files);
  const tags = new Set(["CountStrip", ...[...strips.values()].flat()]);

  it("finds the pages that draw the strip", () => {
    const drawing = files.filter((f) => STRIP.test(read(f))).map((f) => relative(SRC, f));
    for (const file of ["pages/TablesPage.tsx", "pages/SourcesPage.tsx", "pages/MetricsPage.tsx"])
      expect(drawing).toContain(file);
    expect(strips.get("components/admin/TermStatusStrip.tsx")).toEqual(["TermStatusStrip"]);
  });

  const draws = (file: string) => {
    const text = read(join(SRC, file));
    return [...tags].some((tag) => new RegExp(`<${tag}\\b`).test(text));
  };

  it.each(
    files
      .map((f) => relative(SRC, f))
      .filter((f) => !strips.has(f))
      .filter(draws),
  )("%s draws every count strip on its filter's line", (file) => {
    expect(offFilterLine(read(join(SRC, file)), tags), file).toEqual([]);
  });
});
