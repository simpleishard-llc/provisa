// Copyright (c) 2026 Kenneth Stott
// Canary: 8b41d2e6-0f7c-4a93-b5e8-2c69a1f4d307
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// Maintainer 2026-11-28: every (?) ends with a "Read the documentation" link that opens the docs
// section explaining it in a new tab. A field's (?) is drawn by FieldHelp (components/form/
// FieldHelp.tsx), which links its `docs` through DocsLink. This guard reads every component and
// fails a field help given no docs target, and a (?) glyph drawn anywhere but FieldHelp and the
// page's own help (PageHelp), so a new (?) cannot leave the link out. docsTargets.test.ts checks
// that each literal target is a published page and section.

import { describe, expect, it } from "vitest";
import { readFileSync, readdirSync, statSync } from "node:fs";
import { join, relative, resolve } from "node:path";

const SRC = resolve(__dirname, "../../..");

/** A brace expression, nested up to three deep (an arrow function's body, an object literal). */
const BRACES = String.raw`\{(?:[^{}]|\{(?:[^{}]|\{[^{}]*\})*\})*\}`;
const ATTR = String.raw`(?:[^\s=<>{}/]+(?:=(?:"[^"]*"|'[^']*'|${BRACES}))?|\{\.\.\.[^{}]*\})`;
/** A JSX opening (or self-closing) tag: its name and its attributes. */
const TAG = new RegExp(String.raw`<([A-Za-z][\w.]*)((?:\s+${ATTR})*)\s*\/?>`, "g");

/** The components that draw their `help` behind a (?), and FieldHelp itself (its `text`). */
const HELP_PROP: Readonly<Record<string, string>> = {
  FormField: "help",
  LabelWithHelp: "help",
  FieldLabel: "help",
  DiscoverColumnsField: "help",
  ListHead: "help",
  TextField: "help",
  ChoiceField: "help",
  ChoicesField: "help",
  FieldHelp: "text",
};

/** The files that may import the (?) glyph: the field's (?) and the page's own (?). */
const DRAWS_THE_GLYPH = new Set(["components/form/FieldHelp.tsx", "components/PageHelp.tsx"]);

/**
 * Shrinking: files whose field help has no docs target yet, because another job owns them
 * (feat/detail-panel-tabs). A file leaves this list when its help is given a target; the guard
 * fails a file listed here that no longer needs to be.
 */
const NOT_YET_LINKED = new Set([
  "pages/sources/ProfilerFormSection.tsx",
  "pages/sources/SourceFormFieldsExtended.tsx",
]);

/** Each field help in a source text given no docs target, as "line: tag". */
function helpWithoutDocs(text: string): string[] {
  const out: string[] = [];
  for (const m of text.matchAll(TAG)) {
    const [whole, tag, attrs] = m;
    const prop = HELP_PROP[tag];
    if (prop === undefined) continue;
    if (!new RegExp(String.raw`\s${prop}=`).test(attrs)) continue;
    if (/\sdocs=/.test(attrs)) continue;
    const line = text.slice(0, m.index).split("\n").length;
    out.push(`${line}: ${whole.replace(/\s+/g, " ").slice(0, 120)}`);
  }
  return out;
}

/** Whether a source text imports the (?) glyph. */
function importsTheGlyph(text: string): boolean {
  return /import\s*\{[^}]*\b(?:CircleHelp|HelpCircle)\b[^}]*\}\s*from\s*"lucide-react"/.test(text);
}

function components(dir: string): string[] {
  const out: string[] = [];
  for (const name of readdirSync(dir)) {
    const p = join(dir, name);
    if (statSync(p).isDirectory()) {
      if (name !== "__tests__" && name !== "node_modules") out.push(...components(p));
    } else if (name.endsWith(".tsx") && !name.includes(".test.")) out.push(p);
  }
  return out;
}

const FILES = components(SRC).map((file) => ({
  file: relative(SRC, file),
  text: readFileSync(file, "utf8"),
}));

describe("every field (?) links its docs", () => {
  it("fails a field help with no docs target", () => {
    expect(helpWithoutDocs(`<FormField size="short" help={t("x.help")}>`)).toHaveLength(1);
    expect(helpWithoutDocs(`<FieldLabel text="A" help="B" />`)).toHaveLength(1);
    expect(helpWithoutDocs(`<FieldHelp text={t("x")} testId="t" />`)).toHaveLength(1);
    expect(
      helpWithoutDocs(`<ChoiceField\n  label="L"\n  help={t("x", { a: 1 })}\n  testId="t"\n/>`),
    ).toEqual([expect.stringMatching(/^1: <ChoiceField/)]);
  });

  it("passes a field help with a docs target, and a field with no help", () => {
    expect(
      helpWithoutDocs(`<FormField size="short" docs="configuration/#cache" help={t("x")}>`),
    ).toEqual([]);
    expect(helpWithoutDocs(`<FieldHelp text={t("x")} docs={info.docs} />`)).toEqual([]);
    expect(helpWithoutDocs(`<FormField size="short" hint={t("x")}>`)).toEqual([]);
    // A badge's tip is not a (?).
    expect(helpWithoutDocs(`<StatusBadge status="draft" label="Draft" help="h" />`)).toEqual([]);
  });

  it("reads the components that draw a field help", () => {
    const reads = FILES.filter(({ text }) =>
      [...text.matchAll(TAG)].some(([, tag, attrs]) => {
        const prop = HELP_PROP[tag];
        return prop !== undefined && new RegExp(String.raw`\s${prop}=`).test(attrs);
      }),
    ).map(({ file }) => file);
    expect(reads.length).toBeGreaterThan(100);
    expect(reads).toContain("components/admin/settingsCards.tsx");
  });

  it.each(FILES.map(({ file }) => [file]))("%s gives every field help a docs target", (file) => {
    const { text } = FILES.find((f) => f.file === file)!;
    const missing = helpWithoutDocs(text);
    if (NOT_YET_LINKED.has(file)) {
      expect(missing, `${file} is linked: take it off NOT_YET_LINKED`).not.toEqual([]);
    } else {
      expect(missing).toEqual([]);
    }
  });

  it("fails the (?) glyph drawn outside FieldHelp and PageHelp", () => {
    expect(importsTheGlyph(`import { CircleHelp, Plus } from "lucide-react";`)).toBe(true);
    expect(importsTheGlyph(`import { Plus } from "lucide-react";`)).toBe(false);
    const drawing = FILES.filter(({ text }) => importsTheGlyph(text)).map(({ file }) => file);
    expect(drawing.sort()).toEqual([...DRAWS_THE_GLYPH].sort());
  });
});
