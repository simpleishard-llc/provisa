// Copyright (c) 2026 Kenneth Stott
// Canary: 7b4d1a63-2e98-4c5f-9a07-c3e6f8b2d415
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277 rule 14: one command palette, on every screen. The shell draws exactly one
// CommandPalette; no other file draws a spotlight or binds Cmd/Ctrl+K; and every page the shell
// routes to is a page the palette jumps to. NOT_YET_CONVERTED holds the page routes the palette
// does not reach yet (no navigation entry of their own): it may only shrink. A listed route the
// palette reaches, or one the shell no longer routes, fails until it is taken off.

import { readFileSync, readdirSync, statSync } from "node:fs";
import { join, relative, resolve } from "node:path";
import { describe, expect, it } from "vitest";
import { NAV_GROUPS } from "../../navGroups";
import { PAGE_ROUTES, SRC } from "../../__tests__/appRoutes";
import { allPalettePages } from "../paletteEntries";

/** Page routes the palette does not jump to yet: pages reached from the user menu or an admin
 * page's own links, not from a navigation entry. */
const NOT_YET_CONVERTED: ReadonlySet<string> = new Set([
  "/admin/auth",
  "/admin/billing",
  "/admin/encryption",
  "/admin/mcp-server",
  "/admin/system-health",
  "/agents/:name", // one agent of many, opened from Agents
  "/docs",
  "/welcome",
]);

/** The palette and its store: the one place a spotlight is drawn and Cmd/Ctrl+K bound. */
const PALETTE = new Set([
  "components/palette/CommandPalette.tsx",
  "components/palette/paletteStore.ts",
]);
const SPOTLIGHT = /from\s+["']@mantine\/spotlight["']/;
/** A binding of Cmd/Ctrl+K: Mantine's hotkey string, or a key handler reading K. */
const MOD_K = [
  /["'](mod|ctrl|meta|cmd)\s*\+\s*k["']/i,
  /\.key\s*===?\s*["'][kK]["']/,
  /\.code\s*===?\s*["']KeyK["']/,
  /["']Mod-[kK]["']/,
];

const rel = (file: string) => relative(SRC, file);

function sources(dir: string): string[] {
  return readdirSync(dir).flatMap((name) => {
    const path = join(dir, name);
    if (statSync(path).isDirectory())
      return name === "__tests__" || name === "node_modules" ? [] : sources(path);
    return /\.tsx?$/.test(name) && !/\.test\.tsx?$/.test(name) ? [path] : [];
  });
}

const FILES = sources(SRC).map((file) => ({
  file: rel(file),
  text: readFileSync(file, "utf8"),
}));

/** The palette's pages, as their routes are written (a route of its own, not a query). */
const PALETTE_ROUTES = new Set(allPalettePages().map((p) => p.to.split("?")[0]));

describe("commandPaletteGuard", () => {
  it("the shell draws exactly one CommandPalette", () => {
    const app = readFileSync(resolve(SRC, "App.tsx"), "utf8");
    expect(app.match(/<CommandPalette\b/g)).toHaveLength(1);
    const drawers = FILES.filter(
      ({ file, text }) => file !== "App.tsx" && /<CommandPalette\b/.test(text),
    ).map(({ file }) => file);
    expect(drawers).toEqual([]);
  });

  it("no other file draws a spotlight or binds Cmd/Ctrl+K", () => {
    const offenders = FILES.filter(
      ({ file, text }) =>
        !PALETTE.has(file) && (SPOTLIGHT.test(text) || MOD_K.some((re) => re.test(text))),
    ).map(({ file }) => file);
    expect(offenders).toEqual([]);
  });

  it("every navigation entry is a page of the palette", () => {
    const entries = NAV_GROUPS.flatMap((g) =>
      g.items.filter((i) => !i.comingSoon).map((i) => i.to),
    );
    expect(entries.filter((to) => !PALETTE_ROUTES.has(to.split("?")[0]))).toEqual([]);
  });

  it("every page route of the shell is a page of the palette, or listed as not yet", () => {
    const routes = [...new Set(PAGE_ROUTES.map((r) => r.path))];
    const missing = routes.filter(
      (path) => !PALETTE_ROUTES.has(path) && !NOT_YET_CONVERTED.has(path),
    );
    expect(missing).toEqual([]);
  });

  it("NOT_YET_CONVERTED only shrinks: each listed route is still routed and still unreached", () => {
    const routes = new Set(PAGE_ROUTES.map((r) => r.path));
    const stale = [...NOT_YET_CONVERTED].filter(
      (path) => !routes.has(path) || PALETTE_ROUTES.has(path),
    );
    expect(stale).toEqual([]);
  });
});
