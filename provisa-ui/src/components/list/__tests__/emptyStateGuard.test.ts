// Copyright (c) 2026 Kenneth Stott
// Canary: 1219c14f-ff8b-498d-8c48-96f94e4a18b4
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277 rule 16: an empty list or panel is drawn by the shared `EmptyState`, which says what to
// do next with the one button that does it, or to a viewer who cannot act names who can. This guard
// reads every component's source (emptyStateRules.ts). The files below drew their empty states as
// muted text before the rule; the list only shrinks, so a new screen that bypasses it fails.

import { describe, it, expect } from "vitest";
import { readFileSync, readdirSync, statSync } from "node:fs";
import { join, relative, resolve } from "node:path";
import { checkEmptyStateRules, type EmptyStateRule } from "./emptyStateRules";

const SRC = resolve(__dirname, "../../..");

/** Screens whose empty states are not yet `EmptyState`s. Remove a file once it is converted. */
const NOT_YET_CONVERTED: readonly string[] = [
  "components/OwnerResolution.tsx",
  "components/SourceTypePicker.tsx",
  "components/WhatsNewModal.tsx",
  "components/admin/AccessReviews.tsx",
  "components/admin/CacheManager.tsx",
  "components/admin/ClassificationKindsTab.tsx",
  "components/admin/ContainerRegistriesTab.tsx",
  "components/admin/DomainsTab.tsx",
  "components/admin/EmbeddedColumns.tsx",
  "components/admin/EnvironmentsTab.tsx",
  "components/admin/GlossaryTab.tsx",
  "components/admin/GrantEditor.tsx",
  "components/admin/LocalUsersTab.tsx",
  "components/admin/MemberAttributes.tsx",
  "components/admin/OrgsTab.tsx",
  "components/admin/PackageRegistriesTab.tsx",
  "components/admin/PlatformRegionsTab.tsx",
  "components/admin/ReportsTab.tsx",
  "components/admin/RolesTab.tsx",
  "components/admin/ScheduledTasks.tsx",
  "components/admin/SecretsTab.tsx",
  "components/admin/StewardshipSummary.tsx",
  "components/admin/SuspendedAccess.tsx",
  "components/admin/TagsTab.tsx",
  "components/admin/TriggerLoad.tsx",
  "components/admin/ontologyImport/OntologyImportsView.tsx",
  "components/admin/syncing/SyncingTab.tsx",
  "components/entitlements/EntitlementGrants.tsx",
  "components/graph/SparqlExportModal.tsx",
  "components/graph3d/GraphExplorer.tsx",
  "components/sql-modeling/CandidatesPanel.tsx",
  "components/sql-modeling/HistoryPanel.tsx",
  "pages/CommandsPage.tsx",
  "pages/DataProductsPage.tsx",
  "pages/ODataPage.tsx",
  "pages/RelationshipsPage.tsx",
  "pages/RequestsPage.tsx",
  "pages/SecurityPage.tsx",
  "pages/SourcesPage.tsx",
  "pages/TeamPage.tsx",
  "pages/context/EntitiesPage.tsx",
  "pages/context/EntityAliasReview.tsx",
  "pages/context/GlossaryPage.tsx",
  "pages/context/SearchResults.tsx",
  "pages/library/LibraryPage.tsx",
  "pages/requests/MySuggestions.tsx",
  "pages/security/SecurityRlsPage.tsx",
  "pages/tables/RegisterTableForm.tsx",
  "pages/tables/TableSuggestions.tsx",
  "pages/tables/WriteGrantsPanel.tsx",
];

function sourceFiles(dir: string): string[] {
  const out: string[] = [];
  for (const name of readdirSync(dir)) {
    const p = join(dir, name);
    if (statSync(p).isDirectory()) {
      if (name !== "__tests__" && name !== "node_modules" && name !== "i18n") {
        out.push(...sourceFiles(p));
      }
    } else if (/\.tsx?$/.test(name) && !/\.test\.tsx?$/.test(name) && !name.endsWith(".d.ts")) {
      out.push(relative(SRC, p));
    }
  }
  return out;
}

const offenders = sourceFiles(SRC)
  .filter((file) => checkEmptyStateRules(readFileSync(join(SRC, file), "utf8")).length > 0)
  .sort();

describe("the empty-state rules fail what they are meant to fail", () => {
  const rules = (source: string): EmptyStateRule[] =>
    checkEmptyStateRules(source).map((v) => v.rule);
  const es = `<EmptyState message={t("a.empty")} action={{ label: t("a.add"), onClick: add }} />`;

  it("a ListEmpty saying text, a translated string or another element", () => {
    expect(rules(`<ListEmpty colSpan={3}>No rows.</ListEmpty>`)).toEqual(["list-empty-text"]);
    expect(rules(`<ListEmpty colSpan={3}>{t("a.none")}</ListEmpty>`)).toEqual(["list-empty-text"]);
    expect(rules(`<ListEmpty colSpan={3}><Text>none</Text></ListEmpty>`)).toEqual([
      "list-empty-text",
    ]);
    expect(rules(`<ListEmpty colSpan={3}>{n === 0 ? "none" : ${es}}</ListEmpty>`)).toEqual([
      "list-empty-text",
    ]);
  });

  it("but not a ListEmpty holding EmptyStates, chosen by a condition or passed through", () => {
    expect(rules(`<ListEmpty colSpan={3} testId="x">${es}</ListEmpty>`)).toEqual([]);
    expect(
      rules(
        `<ListEmpty colSpan={3}>\n  {/* why */}\n  {items.length === 0 ? (${es}) : (${es})}\n</ListEmpty>`,
      ),
    ).toEqual([]);
    expect(rules(`<ListEmpty colSpan={colSpan} testId={emptyTestId}>{empty}</ListEmpty>`)).toEqual(
      [],
    );
  });

  it("a SortGroupTable whose empty is text, but not one whose empty is an EmptyState", () => {
    expect(rules(`<SortGroupTable state={s} empty={t("a.none")} />`)).toEqual([
      "sort-group-empty-text",
    ]);
    expect(rules(`<SortGroupTable state={s} empty="none" />`)).toEqual(["sort-group-empty-text"]);
    expect(rules(`<SortGroupTable state={s} empty={${es}} colSpan={2} />`)).toEqual([]);
    expect(rules(`<SortGroupTable state={s} colSpan={2} />`)).toEqual([]);
  });

  it("an *.empty or *.noMatch key said outside an EmptyState", () => {
    expect(rules(`<Text c="dimmed">{t("glossary.empty")}</Text>`)).toEqual(["empty-key-outside"]);
    expect(rules(`const m = t("metricsPage.noMatch");`)).toEqual(["empty-key-outside"]);
    expect(rules(es)).toEqual([]);
    expect(rules(`<Text>{t("a.emptyHint")}</Text>`)).toEqual([]);
  });

  it("but not an unset field's dash, nor a picker's option list that matches nothing", () => {
    expect(rules(`<Text>{v ?? t("detailFields.empty")}</Text>`)).toEqual([]);
    expect(rules(`<Combobox.Empty>{t("picker.noMatch")}</Combobox.Empty>`)).toEqual([]);
  });
});

describe("REQ-2277 rule 16: every empty list and panel is an EmptyState", () => {
  it("no screen outside the not-yet-converted list bypasses EmptyState", () => {
    const unlisted = offenders.filter((f) => !NOT_YET_CONVERTED.includes(f));
    expect(unlisted).toEqual([]);
  });

  it("the not-yet-converted list only shrinks: a converted screen leaves it", () => {
    const converted = NOT_YET_CONVERTED.filter((f) => !offenders.includes(f));
    expect(converted).toEqual([]);
  });
});
