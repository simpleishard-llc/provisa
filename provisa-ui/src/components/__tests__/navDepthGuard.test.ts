// Copyright (c) 2026 Kenneth Stott
// Canary: 8a3f61d2-5b0c-4e97-b2d8-74c19e6a0f35
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277 rule 3: navigation is at most two levels deep. Level one is the navigation bar (its links
// and its group labels, NAV_BAR) and the user menu; level two is a group's items, drawn as the
// list down the left side (SectionNav). This guard reads the route table (App.tsx) and fails:
// - a page route reached at neither level, unless it is an alias of a page that is (another
//   address of the same page) or an entry page the app sends a reader to once;
// - a group item that is no page route, or a group whose items are not leaves;
// - a component other than the bar, the list and the one vertical menu that draws a navigation
//   element (<nav>, react-router's NavLink), which would be a third level under the list;
// - the bar drawing a second navigation (the row of sub-tabs the list replaced), or a section whose
//   pages the list does not draw;
// - the vertical menu (VerticalNav) changing the route: it picks what a page or dialog shows.

import { describe, it, expect } from "vitest";
import { readFileSync, readdirSync, statSync } from "node:fs";
import { join, relative } from "node:path";
import { NAV_BAR, NAV_GROUPS } from "../navGroups";
import { PAGE_ROUTES, SRC } from "./appRoutes";

/** The user menu's entries that open a page (NavBar.tsx), each with the call that opens it. */
const USER_MENU: Readonly<Record<string, string>> = {
  "/admin/billing": 'navigate("/admin/billing")',
  "/docs": 'docsAnchorProps("/docs")',
};

/** Other addresses of a page reached at level one or two, each opening that page. */
const ALIASES: Readonly<Record<string, { of: string; why: string }>> = {
  "/admin/system-health": { of: "/admin/overview", why: "the dashboard's earlier address" },
  "/admin/mcp-server": { of: "/admin/overview", why: "MCP status sits on the dashboard" },
  "/admin/encryption": { of: "/admin/security", why: "opens Security on its Encryption tab" },
  "/admin/auth": { of: "/admin/security", why: "opens Security on its Authentication tab" },
};

/** Pages the app sends a reader to, never offered as a place to go. */
const ENTRY_PAGES: Readonly<Record<string, string>> = {
  "/welcome": "a new organisation's welcome, opened once when the organisation is made",
};

/** Pages a page of the bar opens, one of many from its list (REQ-2465: Agents). */
const OPENED_FROM: Readonly<Record<string, string>> = {
  ...Object.fromEntries(
    NAV_BAR.flatMap((e) => (e.kind === "link" ? (e.pages ?? []).map((p) => [p.to, e.to]) : [])),
  ),
  "/agents/:name": "/agents",
};

/** The components that draw navigation: the bar, the section's list and the one vertical menu. */
const NAVIGATION_COMPONENTS = new Set([
  "components/NavBar.tsx",
  "components/SectionNav.tsx",
  "components/VerticalNav.tsx",
]);

function componentFiles(dir: string, found: string[] = []): string[] {
  for (const name of readdirSync(dir)) {
    const path = join(dir, name);
    if (statSync(path).isDirectory()) {
      if (name !== "__tests__" && name !== "__mocks__" && name !== "test-utils") {
        componentFiles(path, found);
      }
    } else if (name.endsWith(".tsx") && !name.includes(".test.")) {
      found.push(relative(SRC, path));
    }
  }
  return found;
}

/** Whether a source draws a navigation element: <nav>, or react-router's NavLink. */
export function drawsNavigation(source: string): boolean {
  if (/<nav[\s>]/.test(source)) return true;
  const routerNavLink = /import\s*\{[^}]*\bNavLink\b[^}]*\}\s*from\s*["']react-router(-dom)?["']/;
  return routerNavLink.test(source) && /<NavLink[\s>]/.test(source);
}

const LEVEL_ONE = new Set([
  ...NAV_BAR.flatMap((e) => (e.kind === "link" ? [e.to] : [])),
  ...Object.keys(USER_MENU),
]);
const LEVEL_TWO = new Set(NAV_GROUPS.flatMap((g) => g.items.map((i) => i.to)));
const ROUTE_PATHS = new Set(PAGE_ROUTES.map((r) => r.path));

describe("navigation depth (REQ-2277 rule 3)", () => {
  it("reads the route table", () => {
    expect(PAGE_ROUTES.length).toBeGreaterThan(60);
  });

  it("reaches every page at level one or two", () => {
    const deeper = PAGE_ROUTES.map((r) => r.path).filter(
      (p) =>
        !LEVEL_ONE.has(p) &&
        !LEVEL_TWO.has(p) &&
        !(p in ALIASES) &&
        !(p in ENTRY_PAGES) &&
        !(p in OPENED_FROM),
    );
    expect(deeper).toEqual([]);
  });

  it("opens each user menu page from the user menu", () => {
    const navBar = readFileSync(join(SRC, "components/NavBar.tsx"), "utf8");
    for (const [path, call] of Object.entries(USER_MENU)) {
      expect(navBar.includes(call), `${path}: NavBar.tsx has no ${call}`).toBe(true);
    }
  });

  it("aliases only a page reached at level one or two, and only a route of the app", () => {
    for (const [path, alias] of Object.entries(ALIASES)) {
      expect(ROUTE_PATHS.has(path), `${path} is no route`).toBe(true);
      expect(LEVEL_ONE.has(alias.of) || LEVEL_TWO.has(alias.of), `${path} -> ${alias.of}`).toBe(
        true,
      );
    }
    for (const path of Object.keys(ENTRY_PAGES)) {
      expect(ROUTE_PATHS.has(path), `${path} is no route`).toBe(true);
    }
  });

  it("puts only page routes in a group, as leaves", () => {
    for (const group of NAV_GROUPS) {
      for (const item of group.items) {
        expect(ROUTE_PATHS.has(item.to), `${group.id}: ${item.to} is no page route`).toBe(true);
        expect(Object.keys(item)).not.toContain("items");
      }
    }
  });

  it("draws navigation only in the bar, the list and the vertical menu", () => {
    const drawing = componentFiles(SRC).filter(
      (f) => !NAVIGATION_COMPONENTS.has(f) && drawsNavigation(readFileSync(join(SRC, f), "utf8")),
    );
    expect(drawing).toEqual([]);
  });

  it("draws the second level once, in the list at the left", () => {
    const read = (file: string) => readFileSync(join(SRC, file), "utf8");
    expect(read("components/NavBar.tsx").match(/<nav[\s>]/g)).toHaveLength(1);
    expect(read("components/SectionNav.tsx").match(/<nav[\s>]/g)).toHaveLength(1);
    const app = read("App.tsx");
    expect(app.match(/<SectionNav \/>/g)).toHaveLength(1);
    // Beside the page, in the row that holds it.
    expect(app).toMatch(/<SectionNav \/>\s*<main>/);
  });

  it("keeps the vertical menu off the route", () => {
    const source = readFileSync(join(SRC, "components/VerticalNav.tsx"), "utf8");
    expect(source).not.toMatch(/from\s*["']react-router(-dom)?["']/);
  });

  it("fails a third navigation level", () => {
    expect(
      drawsNavigation(`const X = () => <nav className="sub-sub"><a href="/x">X</a></nav>;`),
    ).toBe(true);
    expect(
      drawsNavigation(
        `import { NavLink } from "react-router-dom";\nconst X = () => <NavLink to="/x">X</NavLink>;`,
      ),
    ).toBe(true);
    // Mantine's NavLink is a list row (a file tree, a term list), not a route.
    expect(
      drawsNavigation(
        `import { NavLink } from "@mantine/core";\nconst X = () => <NavLink label="x" />;`,
      ),
    ).toBe(false);
  });
});
