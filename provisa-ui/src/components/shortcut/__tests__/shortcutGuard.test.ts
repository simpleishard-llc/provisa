// Copyright (c) 2026 Kenneth Stott
// Canary: 1e51b54a-7817-41fa-8ab2-97766789c766
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277 rule 17: a button with a keyboard shortcut shows it, in the viewer's OS key names. This
// guard reads every source file and the English catalog: a shortcut bound around the registry
// (components/shortcut), or a key name written out, fails. The files in NOT_YET_CONVERTED held
// such a binding or label before the rule; the list only shrinks, so a new one fails.

import { describe, it, expect } from "vitest";
import { readFileSync, readdirSync, statSync } from "node:fs";
import { join, relative, resolve } from "node:path";
import {
  checkCatalog,
  checkShortcutSource,
  elementTagWithTestId,
  type ShortcutRule,
} from "./shortcutRules";

const SRC = resolve(__dirname, "../../..");
const EN = join(SRC, "i18n/locales/en");

/** Each offender's count of violations, by rule. Only shrinks. */
const NOT_YET_CONVERTED: Readonly<Record<string, Partial<Record<ShortcutRule, number>>>> = {
  // Ctrl+A selects every node, Ctrl+R re-lays the graph: neither has a button that shows it.
  "components/graph/GraphCanvas.tsx": { "raw-key-binding": 2 },
  // The notebook's Ctrl+Enter, said in a hint line, not on its Run button.
  "pages/DataSciencePage.tsx": { "raw-key-binding": 1 },
  "i18n/locales/en/dataScience.json": { "hard-coded-key-label": 1 },
  // A mouse gesture's modifier (Ctrl/Cmd-scroll to zoom), named for both OSes at once.
  "i18n/locales/en/provisaGraph.json": { "hard-coded-key-label": 1 },
};

/** The work surfaces' run buttons, each drawn by the shortcut button: file, data-testid. */
const RUN_BUTTONS: readonly [string, string][] = [
  ["pages/sql/SqlEditorPanel.tsx", "sql-run"],
  ["pages/GrpcPage.tsx", "grpc-send-btn"],
  ["pages/JsonApiPage.tsx", "jsonapi-run-button"],
];

function sourceFiles(dir: string): string[] {
  const out: string[] = [];
  for (const name of readdirSync(dir)) {
    const p = join(dir, name);
    if (statSync(p).isDirectory()) {
      if (name !== "__tests__" && name !== "node_modules" && name !== "locales") {
        out.push(...sourceFiles(p));
      }
    } else if (/\.tsx?$/.test(name) && !name.includes(".test.") && !name.endsWith(".d.ts")) {
      out.push(relative(SRC, p));
    }
  }
  return out;
}

function tally(file: string, rules: ShortcutRule[]) {
  const counts: Partial<Record<ShortcutRule, number>> = {};
  for (const r of rules) counts[r] = (counts[r] ?? 0) + 1;
  return [file, counts] as const;
}

describe("the shortcut rules fail what they are meant to fail", () => {
  const rules = (source: string) => checkShortcutSource("Sample.tsx", source).map((v) => v.rule);

  it("a keydown handler that tests a modifier and a key itself", () => {
    expect(rules(`if ((e.metaKey || e.ctrlKey) && e.key === "a") selectAll();`)).toEqual([
      "raw-key-binding",
    ]);
    expect(rules(`if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) run();`)).toEqual([
      "raw-key-binding",
    ]);
    // A modifier-click is not a keyboard shortcut.
    expect(rules(`if (e.ctrlKey || e.metaKey) zoom(e.deltaY);`)).toEqual([]);
  });

  it("a hotkey hook or a CodeMirror keymap entry around the registry", () => {
    expect(rules(`useHotkeys([["mod+K", open]]);`)).toEqual(["raw-key-binding"]);
    expect(rules(`onKeyDown={getHotkeyHandler([["mod+Enter", run]])}`)).toEqual([
      "raw-key-binding",
    ]);
    expect(rules(`{ key: "Mod-Enter", run: () => true },`)).toEqual(["raw-key-binding"]);
    expect(rules(`{ key: shortcutKeymapKey("run"), run: () => true },`)).toEqual([]);
    expect(rules(`useShortcut("run", go, true);`)).toEqual(["raw-key-binding"]);
  });

  it("a key name written out, but not in a comment", () => {
    expect(rules(`const tip = "Run query (⌘↵)";`)).toEqual(["hard-coded-key-label"]);
    expect(rules(`const tip = "Press Ctrl+Enter";`)).toEqual(["hard-coded-key-label"]);
    expect(rules(`// Ctrl+Enter runs it`)).toEqual([]);
    expect(checkCatalog(`{"a": {"b": "⌘↵ to run", "c": "Run"}}`)).toEqual([
      { rule: "hard-coded-key-label", line: 0, text: "a.b: ⌘↵ to run" },
    ]);
  });

  it("leaves the registry alone", () => {
    expect(
      checkShortcutSource("components/shortcut/shortcuts.ts", `const l = "Ctrl+Enter";`),
    ).toEqual([]);
  });

  it("finds the element a test id is on, past an icon in its props", () => {
    const src = `<Button size="xs" leftSection={<Play size={11} />} data-testid="go">Go</Button>`;
    expect(elementTagWithTestId(src, "go")).toBe("Button");
    expect(elementTagWithTestId(src, "absent")).toBeNull();
  });
});

describe("every shortcut goes through the registry", () => {
  const found = [
    ...sourceFiles(SRC).map((file) =>
      tally(
        file,
        checkShortcutSource(file, readFileSync(join(SRC, file), "utf8")).map((v) => v.rule),
      ),
    ),
    ...readdirSync(EN)
      .filter((n) => n.endsWith(".json"))
      .map((n) => {
        const file = `i18n/locales/en/${n}`;
        return tally(file, checkCatalog(readFileSync(join(SRC, file), "utf8")).map((v) => v.rule));
      }),
    tally(
      "i18n/locales/en.json",
      checkCatalog(readFileSync(join(SRC, "i18n/locales/en.json"), "utf8")).map((v) => v.rule),
    ),
  ].filter(([, counts]) => Object.keys(counts).length > 0);

  it("no file binds or names a shortcut around the registry beyond its listed count", () => {
    expect(Object.fromEntries(found)).toEqual(NOT_YET_CONVERTED);
  });

  it.each(RUN_BUTTONS)("%s draws %s with the shortcut button", (file, testId) => {
    const source = readFileSync(join(SRC, file), "utf8");
    expect(elementTagWithTestId(source, testId)).toBe("ShortcutButton");
  });
});
