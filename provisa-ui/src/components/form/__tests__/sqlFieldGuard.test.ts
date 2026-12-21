// Copyright (c) 2026 Kenneth Stott
// Canary: 94d9a3d5-dcda-4de2-9fb1-f4ef3c6636d7
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277 (one visual language as shared components; maintainer 2026-12-20): a SQL field in an
// admin form is the app's SQL editor (CodeEditorField language="sql") with the shared button that
// takes it to the SQL Explorer (components/SqlExplorerButton.tsx) beside it, never a bare
// textarea. A view's SQL goes to the Explorer only through that button, never through an inline
// navigate written again in each place.

import { describe, it, expect } from "vitest";
import { existsSync, readFileSync, readdirSync, statSync } from "node:fs";
import { join, relative, resolve } from "node:path";

const SRC = resolve(__dirname, "../../..");
const ADMIN = join(SRC, "components/admin");

/** Admin forms whose SQL field is not yet the shared control, each with what holds it back. Each
 * must still fail the rules: once a file passes, its entry goes, so the list only shrinks. */
const NOT_YET_CONVERTED: Readonly<Record<string, string>> = {
  "components/admin/ScheduledTasks.tsx":
    "a scheduled task's SQL is a statement, not a view: the Explorer cannot save it back until it can return a statement to the form that opened it",
};

type Rule = "sql-textarea" | "sql-field-without-explorer" | "inline-explorer-hand-off";

/** Each JSX element `<Tag ...>` in the source, as its opening tag's text. */
function openingTags(source: string, tag: string): string[] {
  const found: string[] = [];
  const re = new RegExp(`<${tag}\\b`, "g");
  let m: RegExpExecArray | null;
  while ((m = re.exec(source)) !== null) {
    // The opening tag ends at the first `>` outside braces.
    let depth = 0;
    let i = m.index + tag.length + 1;
    for (; i < source.length; i++) {
      const c = source[i];
      if (c === "{") depth++;
      else if (c === "}") depth--;
      else if (c === ">" && depth === 0) break;
    }
    found.push(source.slice(m.index, i + 1));
  }
  return found;
}

/** The rules an admin form's source breaks. */
function formRules(source: string): Rule[] {
  const rules: Rule[] = [];
  const sqlTextarea = openingTags(source, "Textarea").some((tag) =>
    /label=\{t\("[^"]*sql[^"]*"/i.test(tag),
  );
  if (sqlTextarea) rules.push("sql-textarea");
  const sqlEditor = openingTags(source, "CodeEditorField").some((tag) =>
    /language="sql"/.test(tag),
  );
  if (sqlEditor && !/<SqlExplorerButton\b/.test(source)) rules.push("sql-field-without-explorer");
  return rules;
}

/** A view handed to the Explorer by an inline navigate rather than the shared button. */
function handOffRules(source: string): Rule[] {
  return /navigate\(\s*"\/sql"\s*,\s*\{\s*state:\s*\{[^}]*viewTable/.test(source)
    ? ["inline-explorer-hand-off"]
    : [];
}

function tsxFiles(dir: string, found: string[] = []): string[] {
  for (const name of readdirSync(dir)) {
    const path = join(dir, name);
    if (name === "__tests__" || name === "node_modules") continue;
    if (statSync(path).isDirectory()) tsxFiles(path, found);
    else if (path.endsWith(".tsx")) found.push(path);
  }
  return found;
}

const rel = (path: string) => relative(SRC, path);

describe("the SQL field rules fail what they are meant to fail", () => {
  it("a bare textarea for SQL", () => {
    expect(
      formRules(`<Textarea label={t("reportsTab.sqlLabel")} value={sql} onChange={set} />`),
    ).toEqual(["sql-textarea"]);
    expect(formRules(`<Textarea label={t("importTab.yaml")} value={y} />`)).toEqual([]);
  });

  it("a SQL editor without the Explorer button beside it", () => {
    const editor = `<CodeEditorField label={t("x.sql")} language="sql" value={s} onChange={set} />`;
    expect(formRules(editor)).toEqual(["sql-field-without-explorer"]);
    expect(
      formRules(`${editor}<SqlExplorerButton sql={s} data-testid="go">Open</SqlExplorerButton>`),
    ).toEqual([]);
    expect(formRules(`<CodeEditorField language="python" value={s} />`)).toEqual([]);
  });

  it("a view handed to the Explorer inline", () => {
    expect(
      handOffRules(`navigate("/sql", { state: { sql: table.viewSql, viewTable: table } });`),
    ).toEqual(["inline-explorer-hand-off"]);
    // Handing the Explorer a query to run is not editing a view.
    expect(handOffRules(`navigate("/sql", { state: { sql, autoRun: true } });`)).toEqual([]);
  });
});

describe("every admin form's SQL field is the shared control", () => {
  it("no admin form has a SQL field outside it", () => {
    const failures = tsxFiles(ADMIN)
      .filter((path) => !(rel(path) in NOT_YET_CONVERTED))
      .map((path) => ({ file: rel(path), rules: formRules(readFileSync(path, "utf8")) }))
      .filter((f) => f.rules.length > 0);
    expect(failures).toEqual([]);
  });

  it("every file not yet converted still fails, and is still there", () => {
    const passing = Object.keys(NOT_YET_CONVERTED).filter((file) => {
      const path = join(SRC, file);
      return !existsSync(path) || formRules(readFileSync(path, "utf8")).length === 0;
    });
    expect(passing).toEqual([]);
  });

  it("a view goes to the Explorer only through the shared button", () => {
    const inline = tsxFiles(SRC)
      .filter((path) => rel(path) !== "components/SqlExplorerButton.tsx")
      .filter((path) => handOffRules(readFileSync(path, "utf8")).length > 0)
      .map(rel);
    expect(inline).toEqual([]);
  });
});
