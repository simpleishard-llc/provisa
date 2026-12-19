// Copyright (c) 2026 Kenneth Stott
// Canary: 66a000b8-b736-488e-8244-392044e49577
// Canary: placeholder
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277 rule 13: a row's menu carries the same actions as its panel's head. A page with a
// detail panel (SplitPane) whose rows have a RowMenu draws its panel's head with PanelRowActions,
// and both are given the one list the page builds per object: their `actions` are the same
// builder (`actionsOf(row)` in the row, `actionsOf(open)` in the head), never a list written out
// in place. This guard reads the source of each page that renders a SplitPane together with the
// components it imports from its own folder tree (a list drawn in a file of its own). The pages
// below had a row menu before the rule; the list only shrinks.

import { readFileSync, readdirSync, statSync, existsSync } from "node:fs";
import { dirname, join, relative, resolve } from "node:path";
import { describe, expect, it } from "vitest";
import { closeBrace, elementSpans, openingTagEnd } from "./emptyStateRules";

const SRC = resolve(__dirname, "../../..");

/** Pages with a SplitPane and a RowMenu whose head is not yet PanelRowActions. Only shrinks. */
const NOT_YET_CONVERTED: readonly string[] = [];

export type PanelRowActionsRule = "no-panel-row-actions" | "inline-list" | "different-lists";

/** The expression each `<name … actions={…}>` is given, as written. */
export function actionsGiven(source: string, name: string): string[] {
  const out: string[] = [];
  for (const [start] of elementSpans(source, name)) {
    const tag = source.slice(start, openingTagEnd(source, start).end);
    const prop = /\bactions=\{/.exec(tag);
    if (prop === null) continue;
    const open = prop.index + prop[0].length - 1;
    out.push(tag.slice(open + 1, closeBrace(tag, open) - 1).trim());
  }
  return out;
}

/** The builder a list comes from (`actionsOf` of `actionsOf(r)`); null for a list written out. */
function builderOf(expr: string): string | null {
  const m = /^([A-Za-z_$][\w$.]*)\s*(\([\s\S]*\))?$/.exec(expr);
  return m === null ? null : m[1];
}

/** The rules, over the sources of one page (the page and the files it draws its list with). */
export function checkPanelRowActions(sources: readonly string[]): PanelRowActionsRule[] {
  const menus = sources.flatMap((s) => actionsGiven(s, "RowMenu"));
  if (!sources.some((s) => /<RowMenu\b/.test(s))) return [];
  const heads = sources.flatMap((s) => actionsGiven(s, "PanelRowActions"));
  if (!sources.some((s) => /<PanelRowActions\b/.test(s))) return ["no-panel-row-actions"];
  const out: PanelRowActionsRule[] = [];
  const all = [...menus, ...heads].map(builderOf);
  if (all.includes(null)) out.push("inline-list");
  const menuBuilders = new Set(menus.map(builderOf));
  const headBuilders = new Set(heads.map(builderOf));
  const same =
    menuBuilders.size === headBuilders.size && [...menuBuilders].every((b) => headBuilders.has(b));
  if (!same) out.push("different-lists");
  return out;
}

function sourceFiles(dir: string): string[] {
  const out: string[] = [];
  for (const name of readdirSync(dir)) {
    const p = join(dir, name);
    if (statSync(p).isDirectory()) {
      if (name !== "__tests__" && name !== "node_modules" && name !== "i18n") {
        out.push(...sourceFiles(p));
      }
    } else if (/\.tsx$/.test(name) && !/\.test\.tsx$/.test(name)) {
      out.push(p);
    }
  }
  return out;
}

/** The page and the components it imports by a relative path. */
function pageSources(file: string): string[] {
  const text = readFileSync(file, "utf8");
  const imported = [...text.matchAll(/from\s+"(\.{1,2}\/[^"]+)"/g)]
    .map((m) => `${resolve(dirname(file), m[1])}.tsx`)
    .filter((p) => existsSync(p) && !p.startsWith(join(SRC, "components/list")));
  return [text, ...imported.map((p) => readFileSync(p, "utf8"))];
}

const offenders = sourceFiles(SRC)
  .filter((file) => /<SplitPane\b/.test(readFileSync(file, "utf8")))
  .filter((file) => checkPanelRowActions(pageSources(file)).length > 0)
  .map((file) => relative(SRC, file))
  .sort();

describe("the panel-row-actions rules fail what they are meant to fail", () => {
  it("a row menu whose panel's head is not PanelRowActions", () => {
    expect(
      checkPanelRowActions([
        `<SplitPane list={<ListRow><RowMenu actions={actionsOf(r)} /></ListRow>}>
          <PanelActions><PanelDelete itemKey={k} /></PanelActions></SplitPane>`,
      ]),
    ).toEqual(["no-panel-row-actions"]);
  });

  it("a list written out in place, or a different list in the head", () => {
    expect(
      checkPanelRowActions([
        `<RowMenu actions={[{ id: "edit" }]} /><PanelRowActions actions={actionsOf(open)} />`,
      ]),
    ).toEqual(["inline-list", "different-lists"]);
    expect(
      checkPanelRowActions([
        `<RowMenu actions={rowActions(r)} /><PanelRowActions actions={headActions(open)} />`,
      ]),
    ).toEqual(["different-lists"]);
  });

  it("but not one list given to both, in one file or across the page's own files", () => {
    expect(
      checkPanelRowActions([
        `<RowMenu name={n} actions={actionsOf(r)} /><PanelRowActions itemKey={k} actions={actionsOf(open)} />`,
      ]),
    ).toEqual([]);
    expect(
      checkPanelRowActions([
        `<SplitPane list={<Rows actionsOf={actionsOf} />}><PanelRowActions actions={actionsOf(open)} /></SplitPane>`,
        `<ListRow><RowMenu actions={actionsOf(row)} /></ListRow>`,
      ]),
    ).toEqual([]);
    expect(checkPanelRowActions([`<SplitPane list={<Rows />} />`])).toEqual([]);
  });
});

describe("REQ-2277 rule 13: a row menu and its panel's head draw one list", () => {
  it("no page outside the not-yet-converted list breaks the rule", () => {
    expect(offenders.filter((f) => !NOT_YET_CONVERTED.includes(f))).toEqual([]);
  });

  it("the not-yet-converted list only shrinks: a converted page leaves it", () => {
    expect(NOT_YET_CONVERTED.filter((f) => !offenders.includes(f))).toEqual([]);
  });

  it("reads at least one page that draws both", () => {
    const both = sourceFiles(SRC).filter((file) => {
      const sources = pageSources(file);
      return (
        /<SplitPane\b/.test(sources[0]) &&
        sources.some((s) => /<RowMenu\b/.test(s)) &&
        sources.some((s) => /<PanelRowActions\b/.test(s))
      );
    });
    expect(both.length).toBeGreaterThan(0);
  });
});
