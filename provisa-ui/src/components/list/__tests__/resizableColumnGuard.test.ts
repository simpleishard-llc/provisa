// Copyright (c) 2026 Kenneth Stott
// Canary: 60584e12-482c-4efb-83ef-673106f273a5
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277 (maintainer 2026-12-20): a list column laid out at the left of a work surface is
// resizable, with the one splitter (SplitHandle) and the one kept size (useResizableSize) that
// Polly's panel, SplitPane and the Explore surfaces use. Such a column is drawn as a box that does
// not shrink (`flexShrink: 0`) and has a fixed width of a column (100px or more) or a divider at its end
// (`borderInlineEnd`). A file that draws one renders a SplitHandle and sizes it with
// useResizableSize. NOT_RESIZABLE holds each exception with its reason; it is empty.

import { readFileSync, readdirSync, statSync } from "node:fs";
import { join, relative } from "node:path";
import { describe, expect, it } from "vitest";

const SRC = join(__dirname, "..", "..", "..");

/** Each file allowed a fixed left column, with why. Only shrinks. */
const NOT_RESIZABLE: Readonly<Record<string, string>> = {};

function sources(dir: string): string[] {
  return readdirSync(dir).flatMap((name) => {
    const path = join(dir, name);
    if (statSync(path).isDirectory()) return name === "__tests__" ? [] : sources(path);
    return /\.tsx$/.test(name) && !/\.test\.tsx$/.test(name) ? [path] : [];
  });
}

/** The text of a file with its comments taken out: a comment may name what it does not do. */
function code(text: string): string {
  return text.replace(/\/\*[\s\S]*?\*\//g, "").replace(/(^|[^:])\/\/.*$/gm, "$1");
}

/** The `style={{ ... }}` objects in `body`, each to its closing braces. */
function styles(body: string): string[] {
  const out: string[] = [];
  const start = /style=\{\{/g;
  for (let m = start.exec(body); m !== null; m = start.exec(body)) {
    let depth = 2;
    let i = m.index + m[0].length;
    for (; i < body.length && depth > 0; i++) {
      if (body[i] === "{") depth++;
      else if (body[i] === "}") depth--;
    }
    out.push(body.slice(m.index, i));
  }
  return out;
}

/** Whether a style draws a fixed column beside the rest of its row. */
function isFixedColumn(style: string): boolean {
  return (
    /\bflexShrink:\s*0\b/.test(style) &&
    (/\bborderInlineEnd:/.test(style) || /(^|[^\w-])width:\s*\d{3,}\s*[,}]/.test(style))
  );
}

/** Why a file's fixed left column is not resizable, or null when it is (or it has none). */
function offence(text: string): string | null {
  const body = code(text);
  if (!styles(body).some(isFixedColumn)) return null;
  if (!/<SplitHandle\b/.test(body)) return "no SplitHandle";
  if (!/\buseResizableSize\b/.test(body)) return "no useResizableSize";
  return null;
}

const found = new Map<string, string>();
for (const path of sources(SRC)) {
  const what = offence(readFileSync(path, "utf8"));
  if (what !== null) found.set(relative(SRC, path).split("\\").join("/"), what);
}

describe("the resizable-column rule fails what it is meant to fail", () => {
  it("a fixed column with a divider and no handle", () => {
    const fixed = `<div style={{ width: 340, flexShrink: 0, display: "flex",
      borderInlineEnd: "1px solid var(--border)" }}>{list}</div><div>{detail}</div>`;
    expect(offence(fixed)).toBe("no SplitHandle");
  });

  it("a fixed-width column with no divider", () => {
    expect(offence(`<div style={{ width: 240, flexShrink: 0 }}>{tree}</div>`)).toBe(
      "no SplitHandle",
    );
  });

  it("a handle with no kept size", () => {
    expect(
      offence(`<div style={{ width: 240, flexShrink: 0 }}>{t}</div><SplitHandle testId="h" />`),
    ).toBe("no useResizableSize");
  });

  it("passes a column sized by the kept size, beside its handle", () => {
    const resizable = `const s = useResizableSize("k", o);
      <div ref={s.ref} style={{ width: s.size, flexShrink: 0 }}>{list}</div>
      <SplitHandle onPointerDown={s.startResize} onKeyDown={s.onHandleKeyDown} testId="h" />`;
    expect(offence(resizable)).toBeNull();
  });

  it("passes what is not a column: no fixed width or divider, or one that shrinks", () => {
    expect(
      offence(`<Box style={{ flexShrink: 0, paddingInlineEnd: "0.5rem" }}>i</Box>`),
    ).toBeNull();
    expect(offence(`<div style={{ width: 340, maxWidth: "90%" }}>{c}</div>`)).toBeNull();
    expect(offence(`<div style={{ minWidth: 160, flexShrink: 0 }}>{c}</div>`)).toBeNull();
    // A bar or a swatch is narrower than any column.
    expect(offence(`<div style={{ width: 14, height: 8, flexShrink: 0 }} />`)).toBeNull();
  });

  it("reads a style past a nested object", () => {
    expect(styles(`<a style={{ a: { b: 1 }, width: 2 }} />`)).toEqual([
      "style={{ a: { b: 1 }, width: 2 }}",
    ]);
  });
});

describe("every fixed left list column is resizable (REQ-2277)", () => {
  it("no file draws one without the splitter but those excepted", () => {
    const bare = [...found]
      .filter(([rel]) => !(rel in NOT_RESIZABLE))
      .map(([rel, what]) => `${rel}: ${what}`);
    expect(bare).toEqual([]);
  });

  it("each exception still draws one: the list only shrinks", () => {
    expect(Object.keys(NOT_RESIZABLE).filter((rel) => !found.has(rel))).toEqual([]);
  });

  it("the Ontology term list and the schema trees use the splitter", () => {
    for (const rel of [
      "components/admin/TermListColumn.tsx",
      "components/sql-modeling/SchemaSidebar.tsx",
      "pages/sql/SchemaBrowser.tsx",
    ]) {
      const body = code(readFileSync(join(SRC, rel), "utf8"));
      expect(body, rel).toMatch(/<SplitHandle\b/);
      expect(body, rel).toMatch(/\buseResizableSize</);
    }
  });
});
