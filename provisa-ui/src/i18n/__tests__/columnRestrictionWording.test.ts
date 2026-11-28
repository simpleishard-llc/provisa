// Copyright (c) 2026 Kenneth Stott
// Canary: e25b0d6c-e8df-4693-b0ef-cf50547fcd8a
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2365: a column's role list (visible_to) is a column restriction, never a grant. Grant is a
// verb only: giving a person a role or an entitlement. This guard reads every English catalog and
// fails on a value that calls the list a read grant or a column grant, and on any grant wording in
// the restriction cell's namespace. The labels that head the list say Restricted to.

import { describe, it, expect } from "vitest";
import { readFileSync, readdirSync } from "node:fs";
import { join, resolve } from "node:path";

const LOCALES = resolve(__dirname, "../locales");
const GRANT_NOUN = /\b(read|column)[ -]grants?\b/i;

function values(node: unknown, path: string, out: [string, string][]): [string, string][] {
  if (typeof node === "string") out.push([path, node]);
  else if (node && typeof node === "object")
    for (const [k, v] of Object.entries(node)) values(v, path ? `${path}.${k}` : k, out);
  return out;
}

const read = (file: string): [string, string][] =>
  values(JSON.parse(readFileSync(join(LOCALES, file), "utf8")), "", []);

const catalogs = [
  "en.json",
  ...readdirSync(join(LOCALES, "en"))
    .filter((f) => f.endsWith(".json"))
    .map((f) => `en/${f}`),
];

describe("a column's role list is a restriction in the English catalogs", () => {
  it("finds the grant nouns when they are there", () => {
    expect(GRANT_NOUN.test("Read grants")).toBe(true);
    expect(GRANT_NOUN.test("column grants and write grants")).toBe(true);
    expect(GRANT_NOUN.test("Write grants")).toBe(false);
    expect(GRANT_NOUN.test("Restricted to")).toBe(false);
  });

  it("no value calls it a read grant or a column grant", () => {
    const found = catalogs.flatMap((file) =>
      read(file)
        .filter(([, v]) => GRANT_NOUN.test(v))
        .map(([k, v]) => `${file}::${k}: ${v}`),
    );
    expect(found).toEqual([]);
  });

  it("the restriction cell's namespace says no grant at all", () => {
    const cell = read("en/restrictedToCell.json");
    expect(cell.length).toBeGreaterThan(0);
    expect(cell.filter(([, v]) => /grant/i.test(v))).toEqual([]);
  });

  it("heads every column's role list Restricted to", () => {
    const label = (file: string, key: string) => Object.fromEntries(read(file))[key];
    expect(label("en/tableReadView.json", "tableReadView.colVisibleTo")).toBe("Restricted to");
    expect(label("en/registerTableForm.json", "registerTableForm.colHeaderVisibleTo")).toBe(
      "Restricted to",
    );
    expect(label("en/tableEditForm.json", "tableEditForm.visibleToHeader")).toBe("Restricted to");
    expect(label("en/commandFormFields.json", "commandFormFields.colVisibleTo")).toBe(
      "Restricted to",
    );
  });
});
