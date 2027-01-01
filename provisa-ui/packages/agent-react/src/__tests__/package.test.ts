// Copyright (c) 2026 Kenneth Stott
// Canary: 209df13d-76e6-4b2b-8ede-89d592b47ba4
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2468: what the package brings to an application: React is the application's own, and all it
// depends on is open source under a permissive license.

import { readdirSync, readFileSync } from "node:fs";
import { resolve } from "node:path";
import { expect, it } from "vitest";

const PACKAGE = resolve(__dirname, "../..");
const SRC = resolve(PACKAGE, "src");
const read = (path: string) => readFileSync(path, "utf8");
const manifest = JSON.parse(read(resolve(PACKAGE, "package.json"))) as {
  dependencies: Record<string, string>;
  peerDependencies: Record<string, string>;
};
const PERMISSIVE = new Set(["MIT", "ISC", "BSD-2-Clause", "BSD-3-Clause", "Apache-2.0", "0BSD"]);

it("imports React, its own files and what it declares, and nothing else", () => {
  const sources = readdirSync(SRC).filter((f) => /\.tsx?$/.test(f));
  const outside = new Set(
    sources
      .flatMap((f) => [
        ...read(resolve(SRC, f)).matchAll(/^(?:import|\}|export).*from "([^"]+)"/gm),
      ])
      .map(([, from]) => from)
      .filter((from) => !/^\.\/\w+\.js$/.test(from)),
  );
  expect([...outside].sort()).toEqual(["react", ...Object.keys(manifest.dependencies)].sort());
  expect(Object.keys(manifest.peerDependencies)).toEqual(["react"]);
});

it("depends only on what is under a permissive license, all the way down", () => {
  const lock = JSON.parse(read(resolve(PACKAGE, "../../package-lock.json"))) as {
    packages: Record<string, { license?: string; dependencies?: Record<string, string> }>;
  };
  const seen = new Map<string, string | undefined>();
  const visit = (name: string, from: string) => {
    // As Node finds it: beside the package that asks for it, else further up.
    let at = from;
    while (!(`${at}node_modules/${name}` in lock.packages)) {
      expect(at, `${name} is in the lock file`).not.toBe("");
      const up = at.slice(0, -1).lastIndexOf("node_modules/");
      at = at.slice(0, up);
    }
    const path = `${at}node_modules/${name}`;
    if (seen.has(path)) return;
    const { license, dependencies = {} } = lock.packages[path];
    seen.set(path, license);
    for (const next of Object.keys(dependencies)) visit(next, `${path}/`);
  };
  for (const name of Object.keys(manifest.dependencies)) visit(name, "");
  expect(seen.size).toBeGreaterThan(Object.keys(manifest.dependencies).length);
  expect([...seen].filter(([, license]) => !PERMISSIVE.has(license ?? ""))).toEqual([]);
});

it("is styled by CSS variables of its own name, each with a value until it is set", () => {
  const css = read(resolve(SRC, "styles.css")).replace(/\/\*[\s\S]*?\*\//g, "");
  const set = [...css.matchAll(/(--_[\w-]+): var\(--provisa-chat-[\w-]+, .+\);/g)].map((m) => m[1]);
  const used = new Set([...css.matchAll(/var\((--_[\w-]+)\)/g)].map((m) => m[1]));
  expect([...used].sort()).toEqual([...set].sort());
  // A rule touches nothing outside the chat.
  for (const [, selectors] of css.matchAll(/(?:^|\})\s*([^{}]+)\{/g))
    for (const selector of selectors.split(",")) expect(selector.trim()).toMatch(/^\.provisa-chat/);
});
