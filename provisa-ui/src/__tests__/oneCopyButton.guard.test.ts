// Copyright (c) 2026 Kenneth Stott
// Canary: 13fdb76e-1b33-4cf4-b1aa-9da5b9ed5747
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// A button that copies a text is the shared one (components/CopyButton.tsx): one icon, one tooltip,
// one check mark once copied. No other file writes to the clipboard, itself or through Mantine's own
// CopyButton and useClipboard. The files below still do, each with its count and why; the list only
// shrinks, so a new hand-made copy button fails.

import { describe, it, expect } from "vitest";
import { readdirSync, readFileSync, statSync } from "node:fs";
import { join, relative, resolve } from "node:path";

const SRC = resolve(__dirname, "..");
const SHARED = "components/CopyButton.tsx";

const LEFT: Readonly<Record<string, [number, string]>> = {
  "components/admin/OrgsTab.tsx": [1, "no button: creating an invitation copies its link"],
  "pages/TeamPage.tsx": [1, "no button: creating an invitation copies its link"],
  "components/MermaidDiagram.tsx": [1, "one of the diagram's floating canvas controls"],
  "components/provisa-graph/GraphControls.tsx": [1, "one of the graph's floating canvas controls"],
  "pages/SqlPage.tsx": [1, "one of the SQL editor's floating bar of icons, beside Prettify"],
  "pages/sql/useResultsGrid.ts": [
    1,
    "the result grid's toolbar: a named button that builds the text of the rows shown on click",
  ],
  "pages/McpExplorePage.tsx": [1, "the named Copy config button of Connect Claude Desktop"],
  "plugins/table-view.tsx": [2, "GraphiQL's response toolbar; its CSV is fetched on click"],
  "plugins/provisa-tools.tsx": [3, "GraphiQL's own plugin panel, drawn in GraphiQL's style"],
};

function sources(dir: string): string[] {
  return readdirSync(dir).flatMap((name) => {
    const path = join(dir, name);
    if (statSync(path).isDirectory()) return name === "__tests__" ? [] : sources(path);
    return /\.(ts|tsx)$/.test(name) && !/\.test\.tsx?$/.test(name) ? [path] : [];
  });
}

/** The code of a file without its comments. */
function code(text: string): string {
  return text.replace(/\/\*[\s\S]*?\*\//g, "").replace(/(^|[^:"'`])\/\/.*$/gm, "$1");
}

const CLIPBOARD = /\bnavigator\s*\??\.\s*clipboard\b/g;
const MANTINE_COPY =
  /import\s*\{[^}]*\b(?:CopyButton|useClipboard)\b[^}]*\}\s*from\s*["']@mantine\/[^"']+["']/g;

function copies(text: string): number {
  const own = code(text);
  return [...own.matchAll(CLIPBOARD), ...own.matchAll(MANTINE_COPY)].length;
}

describe("a text is copied by the shared copy button", () => {
  it("no component but the shared one, and the ones left, writes to the clipboard", () => {
    const found = Object.fromEntries(
      sources(SRC)
        .map((path): [string, number] => [
          relative(SRC, path).split("\\").join("/"),
          copies(readFileSync(path, "utf8")),
        ])
        .filter(([file, count]) => file !== SHARED && count > 0),
    );
    const left = Object.fromEntries(Object.entries(LEFT).map(([file, [count]]) => [file, count]));
    expect(found).toEqual(left);
  });

  it("counts a direct write, an optional one and Mantine's own button, not a comment", () => {
    expect(copies("navigator.clipboard.writeText(a); navigator.clipboard?.writeText(b);")).toBe(2);
    expect(copies('import {\n  Button,\n  CopyButton,\n} from "@mantine/core";')).toBe(1);
    expect(copies('import { CopyButton } from "../components/CopyButton";')).toBe(0);
    expect(copies("// navigator.clipboard is the shared button's\n")).toBe(0);
  });
});
