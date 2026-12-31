// Copyright (c) 2026 Kenneth Stott
// Canary: 6fdd307d-75fd-43de-8377-507d5f9cf10d
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277 (amended 2026-12-20, DETAIL TABS SCROLL IN ONE ROW): a detail panel's tabs never wrap;
// the shared tab bar (DetailTabList) keeps them on one row that scrolls. This guard reads every
// component and fails a tab bar drawn with Mantine's Tabs.List directly, unless it is listed below
// as not a detail panel's tabs, with the reason. A new tab bar is therefore either the shared one or
// a listed exception, and a detail panel cannot bypass the shared bar.

import { describe, it, expect } from "vitest";
import { readFileSync, readdirSync, statSync } from "node:fs";
import { join, relative, resolve } from "node:path";

const SRC = resolve(__dirname, "../../..");
const SHARED = "components/detail/DetailTabList.tsx";

/** The detail panels' tab bars: each draws its tabs with the shared bar. */
const DETAIL_TAB_BARS = [
  "pages/tables/TableSectionTabs.tsx",
  "pages/tables/ColumnTabs.tsx",
  "pages/sources/SourceSectionTabs.tsx",
  "pages/commands/CommandBindings.tsx",
  "pages/context/EntityPanel.tsx",
  "pages/library/LibraryDetail.tsx",
  "pages/SecurityPage.tsx",
  "pages/TeamPage.tsx",
  "components/admin/TermEntityTab.tsx",
  "components/relationships/RelationshipSectionTabs.tsx",
];

/** Tab bars that are not a detail panel's tabs, and why. */
const NOT_DETAIL: Readonly<Record<string, string>> = {
  "components/StatementTabs.tsx": "the SQL editor's open statements: a work surface's own strip",
  "components/SqlModelingModal.tsx": "a modal's panes, not a detail panel",
  "components/admin/CacheManager.tsx": "a settings page's top-level tabs",
  "components/admin/SecurityManager.tsx": "a settings page's top-level tabs",
  "components/admin/RegionEngineTabs.tsx": "a settings page's regions, one tab each",
  "components/admin/ObservabilityTab.tsx": "a settings page's top-level tabs",
  "components/admin/OrgsTab.tsx": "a page's view switch over its list",
  "components/admin/PlatformRegionsTab.tsx": "a settings page's top-level tabs",
  "components/admin/TagsTab.tsx": "a filter over the tags list (its scope bar)",
  "components/admin/EnvironmentsTab.tsx": "a settings page's top-level tabs",
  "components/explore/ResultPanel.tsx": "Explore's result views: a work surface",
  "pages/RequestsPage.tsx": "a page's view switch over its list",
  "pages/GrpcPage.tsx": "the gRPC console's panes: a work surface",
  "pages/tables/YourDataStep.tsx": "a wizard step's files, one tab each",
  "pages/sources/ReviewSamplesStep.tsx": "a wizard step's samples, one tab each",
  "pages/context/GlossaryPage.tsx": "the glossary list's sort order",
  "pages/context/EntitiesPage.tsx": "a page's view switch over its list",
  "pages/jsonapi/CommandCallPanel.tsx": "a query console's result views: a work surface",
  "pages/library/LibraryWriteForm.tsx": "an editor's write and preview panes",
  "pages/sql/ConvertToApiModal.tsx": "a modal's panes, not a detail panel",
};

function sourceFiles(dir: string): string[] {
  const out: string[] = [];
  for (const name of readdirSync(dir)) {
    const p = join(dir, name);
    if (statSync(p).isDirectory()) {
      if (name !== "__tests__" && name !== "node_modules") out.push(...sourceFiles(p));
    } else if (name.endsWith(".tsx") && !name.includes(".test.")) {
      out.push(relative(SRC, p));
    }
  }
  return out;
}

const read = (rel: string) => readFileSync(join(SRC, rel), "utf8");

describe("detail tab bars use the shared one-row bar", () => {
  const drawsListDirectly = sourceFiles(SRC).filter(
    (f) => f !== SHARED && /<Tabs\.List\b/.test(read(f)),
  );

  it("no tab bar draws Tabs.List directly unless it is listed as not a detail panel's", () => {
    expect(drawsListDirectly.filter((f) => !(f in NOT_DETAIL)).sort()).toEqual([]);
  });

  it("every listed exception still draws a tab bar of its own", () => {
    expect(Object.keys(NOT_DETAIL).filter((f) => !drawsListDirectly.includes(f))).toEqual([]);
  });

  it.each(DETAIL_TAB_BARS)("%s draws its tabs with DetailTabList", (file) => {
    const text = read(file);
    expect(text).toMatch(/<DetailTabList\b/);
    expect(text).not.toMatch(/<Tabs\.List\b/);
  });

  it("the shared bar never lets its row wrap", () => {
    const text = read(SHARED);
    expect(text).toMatch(/flexWrap:\s*"nowrap"/);
    expect(text).not.toMatch(/flexWrap:\s*"wrap"/);
  });
});
