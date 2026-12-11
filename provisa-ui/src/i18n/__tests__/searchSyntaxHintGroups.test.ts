// Copyright (c) 2026 Kenneth Stott
// Canary: b886bbba-d7d4-45c0-ad3a-7e131944b1e6
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2143: page search reads parentheses as groups. The search field's hint
// (filterInput.syntaxHint) says so in every locale, with the literal "(…)" form.

import { describe, it, expect } from "vitest";
import { readFileSync, readdirSync } from "node:fs";
import { join, resolve } from "node:path";

const LOCALES = resolve(__dirname, "../locales");

const locales = readdirSync(LOCALES, { withFileTypes: true })
  .filter((d) => d.isDirectory())
  .map((d) => d.name);

const hint = (lng: string): string =>
  JSON.parse(readFileSync(join(LOCALES, lng, "filterInput.json"), "utf8")).filterInput.syntaxHint;

describe("the search hint names parentheses grouping", () => {
  it("finds the English locale and its translations", () => {
    expect(locales).toContain("en");
    expect(locales.length).toBeGreaterThan(1);
  });

  it("English says (…) groups", () => {
    expect(hint("en")).toMatch(/\(…\) groups/);
  });

  it.each(locales)("%s shows the (…) form", (lng) => {
    expect(hint(lng)).toContain("(…)");
  });
});
