// Copyright (c) 2026 Kenneth Stott
// Canary: 4b0c2a61-5f1e-4d7a-9a58-6e2f3c9d1b84
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// i18next resolves a count to the plural category of Intl.PluralRules(locale) and renders the bare
// key when that category has no entry. Every count-bearing English key therefore needs, in every
// locale, an entry for each category its counts can reach. An English key with both _one and
// _other is read with any count, so every category the locale can produce is required. An English
// key with only _other is read with counts of 2 and more (English itself renders the bare key for
// 1), so the categories reachable from 2 and more are required.

import { describe, it, expect } from "vitest";
import { existsSync, readFileSync, readdirSync } from "node:fs";
import { join, resolve } from "node:path";

const LOCALES = resolve(__dirname, "../locales");

function flatten(node: unknown, path: string, out: Record<string, string>): Record<string, string> {
  if (node && typeof node === "object")
    for (const [k, v] of Object.entries(node)) flatten(v, path ? `${path}.${k}` : k, out);
  else out[path] = String(node);
  return out;
}

const read = (p: string): Record<string, string> => flatten(JSON.parse(readFileSync(p, "utf8")), "", {});

const namespaces = readdirSync(join(LOCALES, "en")).filter((f) => f.endsWith(".json") && !f.startsWith("."));

const locales = readdirSync(LOCALES, { withFileTypes: true })
  .filter((d) => d.isDirectory() && d.name !== "en" && existsSync(join(LOCALES, d.name, ".tm.json")))
  .map((d) => d.name);

const SAMPLE_COUNTS = [
  ...Array.from({ length: 1000 }, (_, i) => i + 2),
  10_000, 100_000, 1_000_000, 10_000_000, 1_000_000_000,
];

function reachableFromTwo(lng: string): Set<string> {
  const rules = new Intl.PluralRules(lng);
  return new Set(SAMPLE_COUNTS.map((n) => rules.select(n)));
}

describe("every count renders a plural form in every locale", () => {
  it("finds locales to check", () => {
    expect(locales.length).toBeGreaterThan(0);
  });

  for (const lng of locales) {
    it(`${lng}: no count falls through to the bare key`, () => {
      const all = new Intl.PluralRules(lng).resolvedOptions().pluralCategories;
      const from2 = reachableFromTwo(lng);
      const missing: string[] = [];
      const pairs: [string, string][] = [
        ["en.json", `${lng}.json`],
        ...namespaces.map((ns): [string, string] => [`en/${ns}`, `${lng}/${ns}`]),
      ];
      for (const [en, target] of pairs) {
        const enFlat = read(join(LOCALES, en));
        const tgtPath = join(LOCALES, target);
        const tgt = existsSync(tgtPath) ? read(tgtPath) : {};
        for (const [key, text] of Object.entries(enFlat)) {
          if (!key.endsWith("_other") || !text.includes("{{count}}")) continue;
          const base = key.slice(0, -"_other".length);
          const categories = `${base}_one` in enFlat ? all : all.filter((c) => from2.has(c));
          for (const c of categories) if (!(`${base}_${c}` in tgt)) missing.push(`${target} :: ${base}_${c}`);
        }
      }
      expect(missing).toEqual([]);
    });
  }
});
