// Copyright (c) 2026 Kenneth Stott
// Canary: 4da438a4-8a52-4f1f-a6f0-616a46673181
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277 rule 12: every management list shows the shared count strip (list/CountStrip) above it.
// A management list is a standard list (ListTable, SortGroupTable, ListItems) drawn by an object
// management page (a page route that is not a work surface) or by a tab it draws, the first one on
// each path of components the page draws, or one any file draws under a filter box. Such a file draws <CountStrip> before its
// list. NOT_YET_CONVERTED holds the files that do not yet: it may only shrink. A listed file that
// draws the strip, or no longer draws a management list, fails until it is taken off.

import { readFileSync, readdirSync, statSync } from "node:fs";
import { join, relative, resolve } from "node:path";
import { describe, expect, it } from "vitest";
import { WORK_SURFACE_FILES } from "../../../lib/workSurfaces";
import { PAGE_ROUTES, SRC, appComponentFile, drawnChildren } from "../../__tests__/appRoutes";

/** Management lists that draw no count strip yet. Each roll-out job takes its own off. */
const NOT_YET_CONVERTED: ReadonlySet<string> = new Set([
  "components/admin/AccessReviews.tsx",
  "components/admin/AiModelsTab.tsx",
  "components/admin/CacheManager.tsx",
  "components/admin/ClassificationKindsTab.tsx",
  "components/admin/ContainerRegistriesTab.tsx",
  "components/admin/DomainsTab.tsx",
  "components/admin/EnvironmentsTab.tsx",
  "components/admin/GrantEditor.tsx",
  "components/admin/McpServerTab.tsx",
  "components/admin/OrgsTab.tsx",
  "components/admin/PackageRegistriesTab.tsx",
  "components/admin/PlatformRegionsTab.tsx",
  "components/admin/ReportsTab.tsx",
  "components/admin/ScheduledTasks.tsx",
  "components/admin/SecretsTab.tsx",
  "components/admin/SuspendedAccess.tsx",
  "components/admin/SystemHealth.tsx",
  "components/admin/TagsTab.tsx",
  "components/admin/syncing/SyncingTab.tsx",
  "components/entitlements/EntitlementGrants.tsx",
  "pages/RelationshipsPage.tsx",
  "pages/RequestsPage.tsx",
  "pages/SecurityPage.tsx",
  "pages/TeamPage.tsx",
  "pages/context/EntitiesPage.tsx",
  "pages/context/EntityAliasReview.tsx",
  "pages/context/SearchResults.tsx",
  "pages/requests/MySuggestions.tsx",
  "pages/security/SecurityRlsPage.tsx",
  "pages/tables/TableSuggestions.tsx",
]);

/** Lists of one kind of a page's objects, drawn by the page under its one strip and filter. */
const UNDER_THE_PAGES_STRIP: Readonly<Record<string, string>> = {
  "pages/agents/AgentCommands.tsx": "pages/CommandsPage.tsx",
};

/** The shared list parts themselves. */
const LIST_PARTS = new Set(["components/list/ListTable.tsx", "components/list/SortGroupTable.tsx"]);

const LIST = /<(ListTable|SortGroupTable|ListItems)\b/;
const FILTER = /<FilterInput\b/;
const STRIP = /<CountStrip\b/;

const rel = (file: string) => relative(SRC, file);
const read = (file: string) => readFileSync(file, "utf8");

function sources(dir: string): string[] {
  return readdirSync(dir).flatMap((name) => {
    const path = join(dir, name);
    if (statSync(path).isDirectory())
      return name === "__tests__" || name === "node_modules" ? [] : sources(path);
    return /\.tsx$/.test(name) && !/\.test\.tsx$/.test(name) ? [path] : [];
  });
}

/** Whether `text` draws a count strip ahead of its first standard list. */
export function stripAboveList(text: string): boolean {
  const strip = STRIP.exec(text);
  const list = LIST.exec(text);
  return strip !== null && list !== null && strip.index < list.index;
}

/** The files that draw a management list. */
function managementLists(): string[] {
  const found = new Set<string>();
  for (const route of PAGE_ROUTES) {
    // The page's list: the first standard list on each path of components the page draws. A
    // list drawn inside that list's rows or detail is the object's, not the page's.
    const page = appComponentFile(route.component);
    if (WORK_SURFACE_FILES.has(rel(page))) continue;
    // The page and the tabs it draws, each with its own list.
    for (const file of [page, ...drawnChildren(page)])
      if (!WORK_SURFACE_FILES.has(rel(file)) && LIST.test(read(file))) found.add(rel(file));
    const queue = [page];
    const seen = new Set(queue);
    while (queue.length > 0) {
      const file = queue.shift()!;
      if (WORK_SURFACE_FILES.has(rel(file))) continue;
      if (LIST.test(read(file))) {
        found.add(rel(file));
        continue;
      }
      for (const child of drawnChildren(file))
        if (!seen.has(child)) {
          seen.add(child);
          queue.push(child);
        }
    }
  }
  for (const file of sources(SRC)) {
    const text = read(file);
    if (FILTER.test(text) && LIST.test(text)) found.add(rel(file));
  }
  for (const part of LIST_PARTS) found.delete(part);
  return [...found].sort();
}

describe("the rule itself", () => {
  it("takes a strip drawn before the list, and nothing else", () => {
    expect(stripAboveList(`<CountStrip items={x} testId="a" />\n<ListTable testId="b">`)).toBe(
      true,
    );
    expect(stripAboveList(`<ListTable testId="b"></ListTable>\n<CountStrip testId="a" />`)).toBe(
      false,
    );
    expect(stripAboveList(`<ListTable testId="b">`)).toBe(false);
  });
});

describe("REQ-2277 rule 12: every management list draws the count strip above it", () => {
  const lists = managementLists();

  it("finds the management lists", () => {
    expect(lists.length).toBeGreaterThan(20);
    expect(lists).toContain("pages/SourcesPage.tsx");
  });

  it.each(lists.filter((f) => !NOT_YET_CONVERTED.has(f)))(
    "%s draws CountStrip above its list",
    (file) => {
      const drawnBy = UNDER_THE_PAGES_STRIP[file] ?? file;
      expect(stripAboveList(read(resolve(SRC, drawnBy)))).toBe(true);
    },
  );

  it("lets the not-yet-converted list only shrink", () => {
    // Lower this with each list converted; never raise it.
    expect(NOT_YET_CONVERTED.size).toBeLessThanOrEqual(30);
  });

  it("lists as not yet converted only management lists that still lack the strip", () => {
    const converted = [...NOT_YET_CONVERTED].filter((f) => STRIP.test(read(resolve(SRC, f))));
    expect(converted, "draws CountStrip now: take it off NOT_YET_CONVERTED").toEqual([]);
    const gone = [...NOT_YET_CONVERTED].filter((f) => !lists.includes(f));
    expect(gone, "no longer a management list: take it off NOT_YET_CONVERTED").toEqual([]);
  });
});
