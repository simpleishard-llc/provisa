// Copyright (c) 2026 Kenneth Stott
// Canary: b8ed1e46-8303-4871-8298-a59a3922c9cf
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277 (one visual language): the sparkle means AI assistance, nothing else. Sparkles (lucide)
// or IconSparkles (tabler) is drawn only by the files listed below, each on an AI control; a
// prettify or format control draws the broom (lucide BrushCleaning), as GraphiQL's Prettify does.

import { describe, it, expect } from "vitest";
import { readFileSync, readdirSync, statSync } from "node:fs";
import { join, relative, resolve } from "node:path";

const SRC = resolve(__dirname, "../..");

/** The files that draw the sparkle, and the AI control each draws it on. */
const AI_SPARKLE_FILES: Readonly<Record<string, string>> = {
  "components/InlinePolly.tsx": "inline Polly's ask trigger and box (REQ-2436)",
  "components/navGroups.ts": "the AI models admin page",
  "components/admin/GlossaryTab.tsx": "the glossary's generate-with-AI menu",
  "components/relationships/DiscoverControls.tsx": "suggest relationships with AI",
  "pages/tables/DescriptionField.tsx": "generate a description with AI",
};

function sourceFiles(dir: string): string[] {
  const out: string[] = [];
  for (const name of readdirSync(dir)) {
    const p = join(dir, name);
    if (statSync(p).isDirectory()) {
      if (name !== "__tests__" && name !== "node_modules") out.push(...sourceFiles(p));
    } else if (/\.tsx?$/.test(name) && !name.includes(".test.") && !name.endsWith(".d.ts")) {
      out.push(relative(SRC, p));
    }
  }
  return out;
}

/** The local names a source binds to the sparkle icon (lucide Sparkles, tabler IconSparkles). */
export function sparkleNames(source: string): string[] {
  const names: string[] = [];
  const imports = /import\s*\{([^}]*)\}\s*from\s*["'](lucide-react|@tabler\/icons-react)["']/g;
  for (const m of source.matchAll(imports)) {
    const sparkle = m[2] === "lucide-react" ? "Sparkles" : "IconSparkles";
    for (const spec of m[1].split(",")) {
      const [imported, local] = spec.trim().split(/\s+as\s+/);
      if (imported === sparkle) names.push(local ?? imported);
    }
  }
  return names;
}

/** Each sparkle drawn on a control whose label or handler formats code. */
export function sparkleOnFormat(source: string): string[] {
  const hits: string[] = [];
  for (const name of sparkleNames(source)) {
    for (const m of source.matchAll(new RegExp(`<${name}\\b`, "g"))) {
      const control = source.slice(Math.max(0, m.index! - 300), m.index! + 400);
      if (/prettif|formatSql|formatCode|\.format\b|"format"/i.test(control)) hits.push(name);
    }
  }
  return hits;
}

const files = sourceFiles(SRC).map((file) => ({
  file,
  source: readFileSync(join(SRC, file), "utf8"),
}));

describe("the sparkle guard fails what it is meant to fail", () => {
  it("finds lucide Sparkles and tabler IconSparkles, renamed or not, but no other sparkle icon", () => {
    expect(sparkleNames(`import { Play, Sparkles } from "lucide-react";`)).toEqual(["Sparkles"]);
    expect(sparkleNames(`import { Sparkles as S } from "lucide-react";`)).toEqual(["S"]);
    expect(sparkleNames(`import { IconSparkles } from "@tabler/icons-react";`)).toEqual([
      "IconSparkles",
    ]);
    expect(sparkleNames(`import { WandSparkles } from "lucide-react";`)).toEqual([]);
    expect(sparkleNames(`import { Sparkles } from "./mine";`)).toEqual([]);
  });

  it("flags a sparkle on a prettify control, not one on an AI control", () => {
    const head = `import { Sparkles } from "lucide-react";\n`;
    expect(
      sparkleOnFormat(
        head +
          `<CanvasButton\n  label={t("sqlEditorPanel.prettify")}\n  icon={<Sparkles size={14} />}\n/>`,
      ),
    ).toEqual(["Sparkles"]);
    expect(
      sparkleOnFormat(
        head + `<ActionIcon aria-label={t("descriptionField.generateWithAi")}>\n  <Sparkles />`,
      ),
    ).toEqual([]);
  });
});

describe("the sparkle is drawn only on AI assistance", () => {
  it("only the listed files draw the sparkle", () => {
    const drawing = files
      .filter(({ source }) => sparkleNames(source).length > 0)
      .map((f) => f.file);
    expect(drawing.sort()).toEqual(Object.keys(AI_SPARKLE_FILES).sort());
  });

  it("no prettify or format control draws the sparkle", () => {
    const offenders = files
      .filter(({ source }) => sparkleOnFormat(source).length > 0)
      .map((f) => f.file);
    expect(offenders).toEqual([]);
  });

  it("the SQL editor's Prettify draws the broom", () => {
    const panel = files.find((f) => f.file === "pages/sql/SqlEditorPanel.tsx")!.source;
    expect(panel).toMatch(
      /label=\{t\("sqlEditorPanel\.prettify"\)\}\s*icon=\{<BrushCleaning size=\{HOVER_BAR_ICON\} \/>\}/,
    );
  });
});
