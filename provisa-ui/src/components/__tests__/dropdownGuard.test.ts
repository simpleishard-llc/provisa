// Copyright (c) 2026 Kenneth Stott
// Canary: 140a33cf-9784-45ab-8464-efec374477e4
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2367: every dropdown goes through the standard ones (components/Select.tsx), which show at
// most DROPDOWN_LIMIT options and say when more match. This guard reads every source file and
// fails a Select, MultiSelect, Autocomplete or TagsInput imported from @mantine/core anywhere
// else, a limit passed to a dropdown, and a list built by hand on Mantine's Combobox that does
// not take the shared limit.

import { describe, it, expect } from "vitest";
import { readFileSync, readdirSync, statSync } from "node:fs";
import { join, relative, resolve } from "node:path";
import { DROPDOWN_LIMIT } from "../Select";

const SRC = resolve(__dirname, "../..");
const WRAPPER = "components/Select.tsx";
const DROPDOWNS = ["Select", "MultiSelect", "Autocomplete", "TagsInput"];

/** Hand-built Combobox lists that draw a bounded set, and why. */
const BOUNDED: Readonly<Record<string, string>> = {
  "pages/sources/KaggleFormSection.tsx":
    "lists one page of Kaggle search results, which the server caps at 20 (provisa/kaggle/client.py)",
};

function sourceFiles(dir: string): string[] {
  const out: string[] = [];
  for (const name of readdirSync(dir)) {
    const p = join(dir, name);
    if (statSync(p).isDirectory()) {
      if (name !== "node_modules") out.push(...sourceFiles(p));
    } else if (/\.tsx?$/.test(name)) {
      out.push(relative(SRC, p));
    }
  }
  return out;
}

/** The dropdown names a file imports as values from @mantine/core. */
export function mantineDropdownImports(source: string): string[] {
  const found: string[] = [];
  for (const m of source.matchAll(
    /import\s*(type\s*)?\{([^}]*)\}\s*from\s*["']@mantine\/core["']/g,
  )) {
    if (m[1]) continue;
    for (const part of m[2].split(",")) {
      const spec = part.trim();
      if (spec.startsWith("type ")) continue;
      const name = spec.split(/\s+as\s+/)[0].trim();
      if (DROPDOWNS.includes(name)) found.push(name);
    }
  }
  if (/import\s+\*\s+as\s+\w+\s+from\s*["']@mantine\/core["']/.test(source)) found.push("*");
  return found;
}

/** The local names a file gives the standard dropdowns it imports. */
function dropdownNames(source: string): string[] {
  const names: string[] = [];
  for (const m of source.matchAll(
    /import\s*\{([^}]*)\}\s*from\s*["'][./]*(?:components\/)?Select["']/g,
  )) {
    for (const part of m[1].split(",")) {
      const [name, alias] = part.trim().split(/\s+as\s+/);
      if (["Select", "DataMultiSelect", "Autocomplete", "TagsInput"].includes(name.trim())) {
        names.push((alias ?? name).trim());
      }
    }
  }
  return names;
}

/** The opening tag of each element named `name`, read to its closing `>` past any braces. */
function openingTags(source: string, name: string): string[] {
  const tags: string[] = [];
  const re = new RegExp(`<${name}(?![\\w.])`, "g");
  for (const m of source.matchAll(re)) {
    let depth = 0;
    let i = (m.index ?? 0) + m[0].length;
    for (; i < source.length; i += 1) {
      const c = source[i];
      if (c === "{") depth += 1;
      else if (c === "}") depth -= 1;
      else if (c === ">" && depth === 0) break;
    }
    tags.push(source.slice(m.index, i + 1));
  }
  return tags;
}

/** The dropdowns in a file that are given a `limit`. */
export function limitedByCaller(source: string): string[] {
  return dropdownNames(source).flatMap((name) =>
    openingTags(source, name).filter(
      (tag) => /\slimit\s*=/.test(tag) || /\{\s*\.\.\.\s*\{[^}]*\blimit\b/.test(tag),
    ),
  );
}

/** A file that builds a list by hand on Mantine's Combobox without the shared limit. */
export function handBuiltWithoutLimit(source: string): boolean {
  return /\buseCombobox\s*\(/.test(source) && !/\b(limitList|DROPDOWN_LIMIT)\b/.test(source);
}

// This guard's own samples are strings holding the very imports and tags it fails.
const SELF = "components/__tests__/dropdownGuard.test.ts";
const files = sourceFiles(SRC)
  .filter((file) => file !== SELF)
  .map((file) => ({ file, source: readFileSync(join(SRC, file), "utf8") }));

describe("the dropdown rules fail what they are meant to fail", () => {
  it("a dropdown imported from @mantine/core, but not a type or another component", () => {
    expect(mantineDropdownImports(`import { Button, Select } from "@mantine/core";`)).toEqual([
      "Select",
    ]);
    expect(
      mantineDropdownImports(
        `import {\n  MultiSelect as M,\n  TagsInput,\n} from "@mantine/core";`,
      ),
    ).toEqual(["MultiSelect", "TagsInput"]);
    expect(mantineDropdownImports(`import type { SelectProps } from "@mantine/core";`)).toEqual([]);
    expect(mantineDropdownImports(`import { type Select } from "@mantine/core";`)).toEqual([]);
    expect(mantineDropdownImports(`import { Selectable } from "@mantine/core";`)).toEqual([]);
    expect(mantineDropdownImports(`import * as M from "@mantine/core";`)).toEqual(["*"]);
  });

  it("a limit passed to a standard dropdown, under any name it is imported as", () => {
    const head = `import { DataMultiSelect as MultiSelect, Select } from "../Select";\n`;
    expect(limitedByCaller(`${head}<Select data={d} limit={500} />`)).toHaveLength(1);
    expect(
      limitedByCaller(
        `${head}<MultiSelect data={d} renderOption={({ o }) => <b>{o}</b>}\n limit={Infinity} />`,
      ),
    ).toHaveLength(1);
    expect(limitedByCaller(`${head}<Select data={d} {...{ limit: 1e9 }} />`)).toHaveLength(1);
    expect(limitedByCaller(`${head}<Select data={d} searchable />`)).toEqual([]);
    expect(limitedByCaller(`<Table limit={5} />`)).toEqual([]);
  });

  it("a hand-built Combobox list without the shared limit", () => {
    expect(handBuiltWithoutLimit(`const c = useCombobox();`)).toBe(true);
    expect(handBuiltWithoutLimit(`const c = useCombobox(); const l = limitList(x);`)).toBe(false);
    expect(handBuiltWithoutLimit(`const x = 1;`)).toBe(false);
  });
});

describe("every dropdown goes through the standard ones", () => {
  it("the shared limit is 100", () => {
    expect(DROPDOWN_LIMIT).toBe(100);
  });

  it("no dropdown is imported from @mantine/core outside components/Select.tsx", () => {
    const offenders = files
      .filter(({ file }) => file !== WRAPPER)
      .map(({ file, source }) => ({ file, names: mantineDropdownImports(source) }))
      .filter(({ names }) => names.length > 0);
    expect(offenders).toEqual([]);
  });

  it("no dropdown is given its own limit", () => {
    const offenders = files
      .map(({ file, source }) => ({ file, tags: limitedByCaller(source) }))
      .filter(({ tags }) => tags.length > 0);
    expect(offenders).toEqual([]);
  });

  it("the standard dropdowns pass no limit to Mantine", () => {
    const wrapper = files.find(({ file }) => file === WRAPPER);
    if (!wrapper) throw new Error(`${WRAPPER} is missing`);
    const tags = [
      "MantineSelect",
      "MantineMultiSelect",
      "MantineAutocomplete",
      "MantineTagsInput",
    ].flatMap((name) => openingTags(wrapper.source, name));
    expect(tags).toHaveLength(4);
    expect(tags.filter((tag) => /\blimit\b/.test(tag))).toEqual([]);
  });

  it("every hand-built Combobox list takes the shared limit, or draws a bounded set", () => {
    const offenders = files
      .filter(({ file, source }) => !(file in BOUNDED) && handBuiltWithoutLimit(source))
      .map(({ file }) => file);
    expect(offenders).toEqual([]);
  });

  it("each file listed as bounded still builds its list by hand", () => {
    const stale = Object.keys(BOUNDED).filter(
      (file) => !files.some((f) => f.file === file && handBuiltWithoutLimit(f.source)),
    );
    expect(stale).toEqual([]);
  });
});
