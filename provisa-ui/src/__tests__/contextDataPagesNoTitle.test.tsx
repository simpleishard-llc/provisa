// Copyright (c) 2026 Kenneth Stott
// Canary: 47058324-880c-40f3-b921-b259fce66101
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// Maintainer 2026-12-15 and 2026-12-24: every Context and Data page is laid out as the Explore pages
// are: no page title (icon + name) in the header, and the page help (?) at the foot of the
// section's list (placement "list"), drawn by SectionNav. The header keeps its filter and actions.
// The work surfaces of these sections (Context Health, Ontology, Lineage) are held to it too
// (REQ-2277, amended 2026-12-24); no page of the two sections keeps a title.

import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it } from "vitest";
import { NAV_GROUPS } from "../components/navGroups";
import { PAGE_HELP } from "../components/pageHelpRegistry";

const SRC = resolve(__dirname, "..");
const source = (path: string) => readFileSync(resolve(SRC, path), "utf8");

/** Each page of the two sections and the file that draws its header. */
const PAGES: [string, string][] = [
  ["/sources", "pages/SourcesPage.tsx"],
  ["/tables", "pages/TablesPage.tsx"],
  ["/views", "pages/TablesPage.tsx"],
  ["/relationships", "pages/RelationshipsPage.tsx"],
  ["/metrics", "pages/MetricsPage.tsx"],
  ["/commands", "pages/CommandsPage.tsx"],
  ["/lineage", "pages/LineagePage.tsx"],
  ["/context/health", "pages/context/ContextHealthPage.tsx"],
  ["/context/ontology", "components/admin/GlossaryTab.tsx"],
  ["/context/glossary", "pages/context/GlossaryPage.tsx"],
  ["/context/metrics", "pages/MetricsPage.tsx"],
  ["/context/tags", "pages/context/ContextTagsPage.tsx"],
  ["/context/classification", "pages/context/ContextClassificationPage.tsx"],
  ["/context/search", "pages/context/SearchPage.tsx"],
  ["/context/entities", "pages/context/EntitiesPage.tsx"],
  ["/context/documents", "pages/library/LibraryPage.tsx"],
  ["/context/sync", "components/admin/syncing/SyncingTab.tsx"],
];

describe("Context and Data pages have no page title", () => {
  it("lists every page of the two sections", () => {
    const inNav = NAV_GROUPS.filter((g) => g.id === "data" || g.id === "context").flatMap((g) =>
      g.items.filter((item) => !item.comingSoon).map((item) => item.to),
    );
    expect(PAGES.map(([route]) => route).sort()).toEqual([...inNav].sort());
  });

  it.each(PAGES)("%s keeps its help in the section's list", (route) => {
    expect(PAGE_HELP[route].placement).toBe("list");
    expect(PAGE_HELP[route].placement).toBe(PAGE_HELP["/grpc"].placement);
  });

  it.each(PAGES)("%s (%s) draws no PageTitle", (_route, file) => {
    const src = source(file);
    expect(src).not.toMatch(/<PageTitle[\s>]/);
    // The Context wrappers of the shared Admin tabs name no title, so the tab draws none.
    expect(src).not.toMatch(/<(TagsTab|ClassificationKindsTab)[^>]*\btitle=/);
  });

  it("the Admin tabs these pages share keep their title there", () => {
    expect(source("pages/AdminPage.tsx")).toMatch(/<TagsTab title=\{adminTitle\}/);
    expect(source("pages/AdminPage.tsx")).toMatch(/<ClassificationKindsTab title=\{adminTitle\}/);
    expect(PAGE_HELP["/admin/tags"].placement).toBe("title");
    expect(PAGE_HELP["/admin/classification-kinds"].placement).toBe("title");
  });
});
