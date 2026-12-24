// Copyright (c) 2026 Kenneth Stott
// Canary: d3a96f07-52be-4c18-8e7d-91f4b06c2a5e
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2425 (amended 2026-12-23, PIN KEEPS ONE MEANING): in the UI, pin means a result frame kept at
// the top of a graph explorer page; a saved item is a favorite. This guard reads every catalog of
// every locale and fails on any other text that says pin, in English or in the word its locale
// uses for that pin where the word means nothing else.

import { describe, expect, it } from "vitest";
import { readFileSync, readdirSync } from "node:fs";
import { join, resolve } from "node:path";

const LOCALES = resolve(__dirname, "../locales");
const FRAME_PIN = new Set(["graphFrame.pinToTop", "graphFrame.unpinHint"]);

const PIN = /(?<!\p{L})(un|re-?)?pin(s|ned|ning|nable)?(?!\p{L})/iu;
const LOCAL: Record<string, RegExp> = {
  de: /anheft|angeheftet/i,
  fr: /épingl/i,
  he: /נעיצ|נעוצ/,
  hi: /पिन(?! कोड)/, // not a postal PIN code
  ja: /(?<!ッ)ピン(?!グ|ク|チ)/, // not mapping, pink or pinch
  "zh-HK": /釘/,
};

function values(node: unknown, path: string, out: [string, string][]): [string, string][] {
  // A placeholder's name is not text.
  if (typeof node === "string") out.push([path, node.replace(/\{\{.*?\}\}/g, "")]);
  else if (node && typeof node === "object")
    for (const [k, v] of Object.entries(node)) values(v, path ? `${path}.${k}` : k, out);
  return out;
}

const locales = readdirSync(LOCALES, { withFileTypes: true })
  .filter((d) => d.isDirectory())
  .map((d) => d.name);

const textsOf = (locale: string): [string, string][] =>
  [
    `${locale}.json`,
    ...readdirSync(join(LOCALES, locale))
      .filter((f) => f.endsWith(".json") && !f.startsWith("."))
      .map((f) => `${locale}/${f}`),
  ].flatMap((file) => values(JSON.parse(readFileSync(join(LOCALES, file), "utf8")), "", []));

describe("pin means a graph result frame kept on top, and nothing else", () => {
  it("reads every locale, and finds the word when it is there", () => {
    expect(locales).toEqual(expect.arrayContaining(["en", ...Object.keys(LOCAL)]));
    for (const text of ["My pins", "Pinned to it", "Re-pin", "Unpin"])
      expect(PIN.test(text)).toBe(true);
    for (const text of ["Mapping", "Tailspin Toys", "pinch"]) expect(PIN.test(text)).toBe(false);
  });

  for (const locale of locales) {
    it(`${locale}: only the result frame's own texts say pin`, () => {
      const found = textsOf(locale)
        .filter(
          ([key, text]) => !FRAME_PIN.has(key) && (PIN.test(text) || LOCAL[locale]?.test(text)),
        )
        .map(([key, text]) => `${key}: ${text}`);
      expect(found).toEqual([]);
    });
  }
});
