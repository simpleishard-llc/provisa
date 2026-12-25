// Copyright (c) 2026 Kenneth Stott
// Canary: 2a3d7b65-7711-4b0b-b09c-0d4af5bbed30
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2367: every list draws one page of rows through the one shared list paging. A file that
// builds a list from `useListSortGroup`, `useListPage` or `ListItems` must draw the shared `ListPager` with it,
// and a list is never paged by a page's own state or slice of `items`.

import { readFileSync, readdirSync, statSync } from "node:fs";
import { join, relative } from "node:path";
import { describe, expect, it } from "vitest";

const SRC = join(__dirname, "..", "..", "..");

function files(dir: string): string[] {
  return readdirSync(dir).flatMap((name) => {
    const path = join(dir, name);
    if (statSync(path).isDirectory()) return name === "node_modules" ? [] : files(path);
    return /\.tsx?$/.test(name) && !/\.test\.tsx?$/.test(name) ? [path] : [];
  });
}

const sources = files(SRC).map((path) => ({
  rel: relative(SRC, path),
  text: readFileSync(path, "utf8"),
}));

// The shared list parts themselves.
const LIST_PARTS = new Set([
  "components/list/ListTable.tsx",
  "components/list/SortGroupTable.tsx",
  "components/list/useListSortGroup.ts",
]);

describe("REQ-2367 every list pages through the shared list paging", () => {
  const listFiles = sources.filter(
    (s) =>
      !LIST_PARTS.has(s.rel) && /\b(useListSortGroup\(|useListPage\(|<ListItems\b)/.test(s.text),
  );

  it("finds the list files", () => {
    expect(listFiles.length).toBeGreaterThan(20);
  });

  it.each(listFiles.map((s) => [s.rel, s.text]))("%s draws the shared ListPager", (_rel, text) => {
    expect(text).toContain("<ListPager");
  });

  it("no list is handed a page cut by its own page", () => {
    const own = sources.filter(
      (s) =>
        /\b(useListSortGroup\(|<ListItems\b)/.test(s.text) &&
        /\bitems=\{pageItems\(|[sS]ortGroup\.items\.(slice|map)\(|\bsort\.items\.(slice|map)\(/.test(
          s.text,
        ),
    );
    expect(own.map((s) => s.rel).filter((r) => !LIST_PARTS.has(r))).toEqual([]);
  });

  it("no list page keeps its own page size or Pagination", () => {
    const own = sources.filter(
      (s) =>
        !LIST_PARTS.has(s.rel) && /<Pagination\b/.test(s.text) && /useListSortGroup\(/.test(s.text),
    );
    expect(own.map((s) => s.rel)).toEqual([]);
  });
});

// A LIST INSIDE A PANEL OR DIALOG PAGES TOO (REQ-2367, amended 2026-12-24). A file with
// more table bodies drawn from an array than shared pagers is named here with its reason, in one of
// two lists.

/** The number of rows does not follow the model or the data, or the list pages itself. */
const NEEDS_NO_PAGER: Record<string, string> = {
  "components/admin/MailTab.tsx":
    "three fixed windows, and the 20 latest messages the server lists",
  "components/admin/SystemHealth.tsx": "one row per protocol the product serves",
  "components/admin/syncing/EntrySync.tsx": "one row per kind of difference",
  "components/entitlements/PersonEntitlements.tsx": "one row per kind of entitlement list",
  "components/sql-modeling/ResultsPanel.tsx": "a query's rows, paged by the results grid itself",
  "components/telemetry/TraceDetailsModal.tsx": "one row per field of a span",
  "pages/commands/CommandBindings.tsx": "one row per binding language",
  "pages/nl/ResultTable.tsx": "the first and last few rows of an answer, never all of them",
  "pages/security/RoleCapabilities.tsx": "one row per right the product defines",
  "pages/sources/LogFields.tsx": "a preview of 20 rows",
  "pages/sql/AnalyzePanes.tsx": "the operators of one query plan, read as a tree",
  "pages/sql/ResultsGrid.tsx": "a query's rows, paged by the results grid itself",
  "plugins/table-view.tsx": "a query's rows, paged by the request itself",
};

/** The rows follow the model or the data and every one is drawn: still to be paged. Paging one
 *  takes it off this list; nothing is added to it. */
const NOT_YET_PAGED: Record<string, string> = {
  "components/PersonalAccessTokens.tsx": "a person's access tokens",
  "components/TableMappingBuilder.tsx": "the columns mapped from a document source",
  "components/UserProfileModal.tsx": "a person's roles and organizations",
  "components/admin/ColumnRules.tsx": "a tag's column rules",
  "components/admin/CommandColumnTags.tsx": "every command's output columns",
  "components/admin/DebugTracePanel.tsx": "the roles a debug hint is offered to",
  "components/admin/ImportTab.tsx": "what an import reported",
  "components/admin/LocalUsersTab.tsx": "a user's role assignments",
  "components/admin/MemberAttributes.tsx": "a member's attributes",
  "components/admin/OntologyDriftPanel.tsx": "the terms whose grounding changed",
  "components/admin/RedactionTab.tsx": "the redaction rules an admin wrote",
  "components/admin/SettingField.tsx": "the entries of a list setting",
  "components/admin/SyntheticDatasetsPanel.tsx": "a synthetic dataset's tables and report",
  "components/admin/TermEditForm.tsx": "the columns a term is grounded on",
  "components/admin/syncing/EntryPanel.tsx": "what a publish or an import refused",
  "components/entitlements/ExpiryRules.tsx": "the expiry rules an admin wrote",
  "components/graph/Inspector.tsx": "the properties of a node, one per column",
  "components/graph/TableView.tsx": "a graph query's rows",
  "components/sql-modeling/CandidatesPanel.tsx": "the relationships a query suggests",
  "components/sql-modeling/HistoryPanel.tsx": "the queries run",
  "components/sql-modeling/ProfilePanel.tsx": "a result's columns, profiled",
  "pages/DataSciencePage.tsx": "a table a notebook cell printed",
  "pages/TablesPage.tsx": "what a column's removal takes with it (its own table list is paged)",
  "pages/commands/CommandColumns.tsx": "a command's output columns with their classifications",
  "pages/data-products/DqRulesModal.tsx": "a product's quality rules",
  "pages/data-products/dataProductDq.tsx": "a product's quality checks",
  "pages/data-products/offers/AddOfferForm.tsx": "the columns a role reads",
  "pages/jsonapi/CommandCallPanel.tsx": "a command's rows",
  "pages/jsonapi/SummaryView.tsx": "a resource's attributes, one per column",
  "pages/library/LibraryCollections.tsx": "the library's collections",
  "pages/sources/SourceOperations.tsx": "a source's commands",
  "pages/sql/ResultsPanel.tsx": "a result's columns, profiled, and the queries run",
  "pages/tables/DataQualityPanel.tsx": "a table's quality checks",
  "pages/tables/IdentityParameters.tsx": "a table's parameters",
  "pages/tables/LatestProfilePanel.tsx": "a table's columns, profiled",
  "pages/tables/ParametersPanel.tsx": "a table's parameters",
  "pages/tables/ProfileClassificationsModal.tsx": "the columns a profile classifies",
  "pages/tables/ProfileConstraintsModal.tsx": "the constraints a profile proposes",
  "pages/tables/QueryPreviewRows.tsx": "the rows a query's preview returned",
  "pages/tables/QueryTableFields.tsx": "a query's arguments",
  "pages/tables/TableReadView.tsx": "a table's columns, profiled (its columns list is paged)",
  "pages/tables/WikidataClassPicker.tsx": "the classes Wikidata offers",
  "pages/tables/qualityReadFields.tsx": "a table's unique keys, checks and checkers",
  "plugins/query-stats-panel.tsx": "the sources a query read",
};

/** The same, drawn as cards and not as table rows, which the check below does not find by itself. */
const CARDS_NOT_YET_PAGED: Record<string, string> = {
  "components/admin/TermReviewQueue.tsx": "the candidate terms a scan proposes",
};

describe("REQ-2367 a list inside a panel or dialog pages too", () => {
  const count = (text: string, of: RegExp) => [...text.matchAll(of)].length;
  // Table bodies whose rows are drawn from an array, less the shared pagers beside them.
  const bodiesWithoutPager = (text: string) =>
    [...text.matchAll(/<(Table\.Tbody|tbody)\b[\s\S]*?<\/\1>/g)].filter((m) => /\.map\(/.test(m[0]))
      .length - count(text, /<ListPager\b/g);
  const unpaged = sources
    .filter((s) => !LIST_PARTS.has(s.rel) && bodiesWithoutPager(s.text) > 0)
    .map((s) => s.rel);
  const named = [...Object.keys(NEEDS_NO_PAGER), ...Object.keys(NOT_YET_PAGED)];

  it("a table without the pager is named with its reason", () => {
    expect(unpaged.filter((rel) => !named.includes(rel))).toEqual([]);
  });

  it("a file named is one that still draws a table without the pager", () => {
    expect(named.filter((rel) => !unpaged.includes(rel))).toEqual([]);
  });

  it("a list drawn as cards without the pager is named too", () => {
    for (const rel of Object.keys(CARDS_NOT_YET_PAGED)) {
      const text = sources.find((s) => s.rel === rel)?.text;
      expect(text, rel).toBeDefined();
      expect(count(text as string, /<ListPager\b/g), rel).toBe(0);
    }
  });

  it("no file is named twice", () => {
    expect(named.length).toBe(new Set(named).size);
  });
});
