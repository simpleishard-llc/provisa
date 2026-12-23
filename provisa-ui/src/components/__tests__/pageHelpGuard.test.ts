// Copyright (c) 2026 Kenneth Stott
// Canary: 2fa828e3-fec0-425b-8bb7-1c1590d4f469
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277 rule 8: every page has the page help (?) in its header, its content in one registry keyed
// by route. This guard reads the app's route table (App.tsx) and fails:
// - a page route with no registry entry, and an entry for no route;
// - an entry whose purpose or paragraph has no English string;
// - a docs link to no page of docs/ that mkdocs.yml publishes, or to no section of that page;
// - an entry whose placement no header of the page draws: "title" needs a PageTitle in the page,
//   "list" a page of a navigation group, whose list carries it, with no PageTitle, "own" a RoutePageHelp in
//   the page's own header. A component shared with Admin may draw its PageTitle only when given a
//   title (`{title !== undefined && <PageTitle`); a "list" page drawing it passes none.

import { describe, it, expect } from "vitest";
import { readFileSync } from "node:fs";
import i18n from "../../i18n";
import { PAGE_HELP } from "../pageHelpRegistry";
import { activeGroupId } from "../navGroups";
import { docsTargetProblem } from "./docsSite";
import { PAGE_ROUTES, appComponentFile, drawnFiles } from "./appRoutes";

const ROUTES = PAGE_ROUTES;

/** A PageTitle drawn only when the component is given a title: the Admin tabs that a Context page
 *  shares without one (maintainer 2026-12-15). */
const OPTIONAL_TITLE = /\{title !== undefined && <PageTitle[\s>]/g;
const ANY_TITLE = /<PageTitle[\s>]/g;
const count = (src: string, re: RegExp) => src.match(re)?.length ?? 0;

describe("page help registry (REQ-2277 rule 8)", () => {
  it("reads the route table", () => {
    expect(ROUTES.length).toBeGreaterThan(60);
    expect(ROUTES.map((r) => r.path)).toEqual(
      expect.arrayContaining(["/sources", "/admin/tags", "/admin/overview", "/python"]),
    );
  });

  it.each(ROUTES.map((r) => [r.path]))("%s has help content", (path) => {
    expect(PAGE_HELP[path], `${path} has no entry in pageHelpRegistry.ts`).toBeDefined();
  });

  it("holds no entry for a route the app does not have", () => {
    const paths = new Set(ROUTES.map((r) => r.path));
    expect(Object.keys(PAGE_HELP).filter((p) => !paths.has(p))).toEqual([]);
  });

  it.each(Object.entries(PAGE_HELP))("%s has its strings in English", (_path, entry) => {
    for (const key of [entry.purpose, ...(entry.more ?? [])]) {
      expect(i18n.exists(key, { lng: "en" }), key).toBe(true);
    }
  });

  it.each(Object.entries(PAGE_HELP))("%s links a docs page and section", (_path, entry) => {
    expect(docsTargetProblem(entry.docs)).toBeNull();
  });

  it.each(ROUTES.map((r) => [r.path, r.component]))(
    "%s draws its help where the registry places it",
    (path, component) => {
      const entry = PAGE_HELP[path];
      expect(entry).toBeDefined();
      const files = drawnFiles(appComponentFile(component));
      const has = (re: RegExp) => files.some((f) => re.test(readFileSync(f, "utf8")));
      const titled = has(/<PageTitle[\s>]/);
      if (entry.placement === "title") expect(titled, `${path}: no PageTitle`).toBe(true);
      if (entry.placement === "list") {
        const sources = files.map((f) => readFileSync(f, "utf8"));
        const always = sources.some((src) => count(src, ANY_TITLE) > count(src, OPTIONAL_TITLE));
        expect(always, `${path} has a PageTitle: place its help there`).toBe(false);
        // A shared tab with an optional title is given none by this page.
        if (sources.some((src) => count(src, OPTIONAL_TITLE) > 0)) {
          const page = readFileSync(appComponentFile(component), "utf8");
          expect(page, `${path} gives its shared tab a title`).not.toMatch(
            /<[A-Z]\w*Tab\b[^>]*\btitle=/,
          );
        }
        const group = activeGroupId(path);
        expect(group, `${path} is in no navigation group with a list`).not.toBeNull();
        expect(group).not.toBe("admin");
      }
      if (entry.placement === "own") {
        expect(titled, `${path} has a PageTitle: place its help there`).toBe(false);
        expect(has(/<RoutePageHelp placement="own"/), `${path}: no RoutePageHelp`).toBe(true);
      }
    },
  );
});
