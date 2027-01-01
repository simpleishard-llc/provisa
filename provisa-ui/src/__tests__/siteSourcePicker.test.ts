// Copyright (c) 2026 Kenneth Stott
// Canary: 719b5f90-d265-4e08-91dd-9741f1abdd75
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// @vitest-environment node

// The marketing site renders the product's source picker from constants.ts. A source added or
// renamed there must be regenerated into the site (node scripts/gen-site-source-picker.mjs).

import fs from "node:fs";
import path from "node:path";
import { describe, it, expect } from "vitest";
// prettier-ignore
// @ts-expect-error the generator is plain ESM outside the UI's tsconfig
import { HOME_ROW, renderPicker, stalePages, REQUIREMENT_ONLY } from "../../../scripts/gen-site-source-picker.mjs";
import { SOURCE_TYPES } from "../pages/sources/constants";

const ROOT = path.resolve(__dirname, "../../..");

// The connector list grows, so no page, README or search description states how many there are
// (maintainer 2027-01-01). Generated docs under site/docs are not the site's own pages.
function pagesAndReadmes(): string[] {
  const pages = fs
    .readdirSync(path.join(ROOT, "site"), { recursive: true, encoding: "utf8" })
    .filter((f) => f.endsWith(".html") && !f.startsWith(`docs${path.sep}`))
    .map((f) => path.join("site", f));
  const readmes = fs.readdirSync(ROOT).filter((f) => /^README(\.[\w-]+)?\.md$/.test(f));
  return [...pages, ...readmes, "mkdocs.yml"];
}

// "connectors", "source drivers", "kinds of source" and "data sources" in the README's ten languages.
const NOUN =
  "connectors|source drivers|kinds of source|(?:data|named) sources|" +
  "Konnektoren|Quelltreiber|Arten von Quellen|Datenquellen|" +
  "conectores|controladores de fuentes|tipos de fuente|fuentes de datos|" +
  "connecteurs|pilotes de sources|types de source|sources de données|" +
  "connettori|driver di sorgente|tipi di sorgente|sorgenti dati|" +
  "drivers de fonte|tipos de fonte|fontes de dados|" +
  "коннектор|драйвер|видов источников|источников данных|" +
  "מחברים|דרייברים|סוגי מקורות|מקורות נתונים|" +
  "连接器|数据源|連接器|數據來源";
const NUMBER = "\\d{2,}\\+?|(?:twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety)(?:-[a-z]+)?|two hundred";
const COUNT = new RegExp(`(?:${NUMBER})\\s*(?:[个個多种種以上]+\\s*)?(?:${NOUN})`, "giu");

describe("site source picker", () => {
  it("lists every type the picker lists, plus the requirement-only additions", async () => {
    const { html } = await renderPicker();
    expect(html.match(/<li class="picker-row">/g)).toHaveLength(SOURCE_TYPES.length + REQUIREMENT_ONLY.length);
  });

  it("renders one entry per source of the home page's row", async () => {
    const { row } = await renderPicker();
    expect(row.match(/<li>/g)).toHaveLength(HOME_ROW.length);
  });

  it("is in step with constants.ts in site/index.html and site/why/sources.html", async () => {
    expect(await stalePages()).toEqual([]);
  });

  it.each(pagesAndReadmes())("states no connector count in %s", (file) => {
    expect(fs.readFileSync(path.join(ROOT, file), "utf8").match(COUNT) ?? []).toEqual([]);
  });

  it("keeps the old addresses of the full list", () => {
    const page = fs.readFileSync(path.join(ROOT, "site/why/sources.html"), "utf8");
    const heading = page.indexOf(">The connectors today</h2>");
    expect(heading).toBeGreaterThan(-1);
    for (const id of ["all-connectors", "today", "the-87", "the-62", "the-61", "the-53"]) {
      const at = [...page.matchAll(new RegExp(`id="${id}"`, "g"))].map((m) => m.index);
      expect(at, id).toHaveLength(1);
      expect(heading - at[0], id).toBeGreaterThan(0);
      expect(heading - at[0], id).toBeLessThan(250);
    }
  });
});
