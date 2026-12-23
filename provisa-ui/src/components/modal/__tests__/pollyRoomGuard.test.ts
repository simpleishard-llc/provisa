// Copyright (c) 2026 Kenneth Stott
// Canary: fd8fb09e-a98e-42ae-bc5e-ae55e07ff669
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277 (amended 2026-12-21, DIALOGS BESIDE POLLY): every dialog makes room for Polly's panel,
// whichever component it is built from. This guard reads the source and fails
// - a Mantine dialog component (Modal, Drawer, Spotlight, Dialog) that App.css's room rule does not
//   name, and
// - a layer drawn by our own CSS (fixed to the window, across it) that does not subtract the room.

import { describe, expect, it } from "vitest";
import { readFileSync, readdirSync, statSync } from "node:fs";
import { join, relative, resolve } from "node:path";
import postcss from "postcss";

const SRC = resolve(__dirname, "../../..");
const ROOM = "var(--polly-room)";

/** Fixed layers that are no dialog, each with why. */
const NOT_DIALOGS: Readonly<Record<string, string>> = {
  ".tour-status-overlay": "the tour's own waiting card, above everything, Polly included",
};

function files(ext: string, dir = SRC): string[] {
  return readdirSync(dir).flatMap((name) => {
    const path = join(dir, name);
    if (statSync(path).isDirectory()) return name.startsWith("__") ? [] : files(ext, path);
    return name.endsWith(ext) && !name.includes(".test.") ? [path] : [];
  });
}

/** The Mantine window-layer components a TSX source draws. */
function mantineLayers(source: string): string[] {
  const imported = [
    ...source.matchAll(/import\s*\{([^}]*)\}\s*from\s*"@mantine\/(?:core|spotlight)"/g),
  ].flatMap((m) => m[1].split(",").map((s) => s.trim()));
  return ["Modal", "Drawer", "Spotlight", "Dialog"].filter((c) => imported.includes(c));
}

/** The components whose layout box the app's CSS sets beside Polly. */
function roomed(css: string): string[] {
  const found: string[] = [];
  postcss.parse(css).walkDecls("width", (d) => {
    if (d.value !== `calc(100% - ${ROOM})` || d.parent?.type !== "rule") return;
    for (const m of (d.parent as postcss.Rule).selector.matchAll(/\.mantine-(\w+)-inner/g)) {
      found.push(m[1]);
    }
  });
  return found;
}

/** The selectors of the window-wide fixed layers in a stylesheet that leave Polly no room. */
function unroomed(css: string): string[] {
  const bad: string[] = [];
  postcss.parse(css).walkRules((rule) => {
    const value: Record<string, string> = {};
    rule.walkDecls((d) => {
      value[d.prop] = d.value;
    });
    if (value.position !== "fixed") return;
    const acrossWindow = value.inset === "0" || /\d(vw|%)/.test(value.width ?? "");
    if (acrossWindow && !Object.values(value).some((v) => v.includes(ROOM))) {
      bad.push(rule.selector);
    }
  });
  return bad;
}

describe("every dialog makes room for Polly (REQ-2277, amended 2026-12-21)", () => {
  it("names every Mantine dialog component the app draws in the room rule", () => {
    const has = roomed(readFileSync(join(SRC, "App.css"), "utf8"));
    const missing = files(".tsx").flatMap((f) =>
      mantineLayers(readFileSync(f, "utf8"))
        .filter((c) => !has.includes(c))
        .map((c) => `${relative(SRC, f)}: ${c}`),
    );
    expect(missing).toEqual([]);
  });

  it("subtracts the room from every window-wide layer of our own CSS", () => {
    const found = files(".css").flatMap((f) =>
      unroomed(readFileSync(f, "utf8"))
        .filter((s) => !(s in NOT_DIALOGS))
        .map((s) => `${relative(SRC, f)}: ${s}`),
    );
    expect(found).toEqual([]);
  });

  it("gives GraphiQL's own dialogs the room", () => {
    const css = readFileSync(join(SRC, "pages/QueryPage.css"), "utf8");
    const rules: string[] = [];
    postcss.parse(css).walkRules((r) => {
      if (r.selector === "body .graphiql-dialog") rules.push(r.toString());
    });
    expect(rules.join("\n")).toContain(ROOM);
  });

  it("fails a dialog that does not make room", () => {
    expect(mantineLayers('import { Drawer, Text } from "@mantine/core";')).toEqual(["Drawer"]);
    expect(roomed(".mantine-Modal-inner { width: 100%; }")).toEqual([]);
    expect(unroomed(".x { position: fixed; inset: 0; }")).toEqual([".x"]);
    expect(unroomed(".x { position: fixed; width: 95vw; }")).toEqual([".x"]);
    expect(unroomed(`.x { position: fixed; width: calc(95vw - ${ROOM}); }`)).toEqual([]);
  });
});
