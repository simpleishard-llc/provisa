// Copyright (c) 2026 Kenneth Stott
// Canary: 4b0e75ee-46fe-4682-8e55-4c4ca1cf00fa
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277 rule 13 (amended 2026-12-19): a time is shown through RelativeTime ("21h ago", the exact
// time on hover), never formatted by hand. This guard reads every source file (relativeTimeRules.ts).
// NOT_YET_CONVERTED holds the files that formatted times by hand before the rule, each with its
// count: a count may only fall, a new file fails, and a file that reaches zero leaves the list.

import { describe, it, expect } from "vitest";
import { existsSync, readFileSync, readdirSync, statSync } from "node:fs";
import { join, relative, resolve } from "node:path";
import { handFormattedTimes } from "./relativeTimeRules";

const SRC = resolve(__dirname, "../..");

/** The one file that formats times: the words RelativeTime shows. */
const THE_FORMATTER = "components/timeWords.ts";

/** Files that format a date that is not a point in time, and why. */
const NOT_A_TIME: Readonly<Record<string, [number, string]>> = {
  "pages/tables/CalendarCreateModal.tsx": [
    1,
    "names the months of the year for a calendar's month picker; no moment is shown",
  ],
};

/** Hand-formatted times from before the rule, per file. Only shrinks. */
const NOT_YET_CONVERTED: Readonly<Record<string, number>> = {
  "components/MaintenanceBanner.tsx": 1,
  "components/PersonalAccessTokens.tsx": 1,
  "components/admin/AccessReviews.tsx": 1,
  "components/admin/BillingTab.tsx": 1,
  "components/admin/CacheManager.tsx": 1,
  "components/admin/FindTermsDialog.tsx": 1,
  "components/admin/LocalUsersTab.tsx": 1,
  "components/admin/MaintenanceTab.tsx": 1,
  "components/admin/ObservabilityTab.tsx": 2,
  "components/admin/OrgsTab.tsx": 4,
  "components/admin/ScheduledTasks.tsx": 1,
  "components/admin/SecretsTab.tsx": 3,
  "components/admin/SuspendedAccess.tsx": 1,
  "components/admin/SyntheticDatasetsPanel.tsx": 1,
  "components/admin/TriggerLoad.tsx": 1,
  "components/admin/ontologyImport/ImportReviewPanel.tsx": 1,
  "components/admin/ontologyImport/OntologyImportsView.tsx": 1,
  "components/admin/syncing/EntryPanel.tsx": 1,
  "components/embedding/useEmbeddingWords.ts": 1,
  "components/graph3d/nodeFacts.tsx": 1,
  "components/lineage/lineage-layout.ts": 1,
  "components/sql-modeling/HistoryPanel.tsx": 2,
  "pages/OnboardOrgPage.tsx": 1,
  "pages/RequestsPage.tsx": 2,
  "pages/TablesPage.tsx": 1,
  "pages/TeamPage.tsx": 3,
  "pages/context/BulkAcceptTermEdges.tsx": 1,
  "pages/context/ContextHealthCards.tsx": 2,
  "pages/context/GoldenRecordsSection.tsx": 1,
  "pages/data-products/ContractView.tsx": 1,
  "pages/data-products/DataProductDetailPanel.tsx": 1,
  "pages/data-products/ProductSyncStatus.tsx": 1,
  "pages/data-products/dataProductDq.tsx": 1,
  "pages/data-products/offers/OfferContracts.tsx": 1,
  "pages/data-products/tabs/RequestsTab.tsx": 1,
  "pages/library/libraryParts.ts": 1,
  "pages/requests/MySuggestions.tsx": 1,
  "pages/security/LlmBudget.tsx": 1,
  "pages/sources/GoogleWorkspaceFields.tsx": 1,
  "pages/sources/Microsoft365Fields.tsx": 1,
  "pages/sql/ResultsPanel.tsx": 2,
  "pages/tables/ProfileDriftPanel.tsx": 1,
  "pages/tables/ProfileRunsModal.tsx": 1,
  "pages/tables/ReplicaBuildLine.tsx": 1,
  "pages/tables/TableSuggestions.tsx": 1,
  "pages/tables/profile3d/drift/ProfileDriftStrata.tsx": 1,
  "pages/tables/qualityReadFields.tsx": 1,
};

function sourceFiles(dir: string): string[] {
  const out: string[] = [];
  for (const name of readdirSync(dir)) {
    const p = join(dir, name);
    if (statSync(p).isDirectory()) {
      if (name !== "__tests__" && name !== "node_modules") out.push(...sourceFiles(p));
    } else if (/\.tsx?$/.test(name) && !name.includes(".test.") && !name.endsWith(".d.ts")) {
      out.push(relative(SRC, p));
    }
  }
  return out;
}

const count = (file: string) => handFormattedTimes(readFileSync(join(SRC, file), "utf8")).length;

describe("the rule finds a hand-formatted time, and only a time", () => {
  const n = (source: string) => handFormattedTimes(source).length;

  it("a Date's locale string, date or time", () => {
    expect(n(`const s = new Date(r.created_at).toLocaleString();`)).toBe(1);
    expect(n(`const s = new Date(t * 1000).toLocaleString(i18n.language);`)).toBe(1);
    expect(n(`const s = d.toLocaleDateString(lang);`)).toBe(1);
    expect(n(`const s = ts.toLocaleTimeString([], { hour: "2-digit" });`)).toBe(1);
    expect(n(`const s = endsAt.toLocaleString();`)).toBe(1);
  });

  it("an Intl.DateTimeFormat", () => {
    expect(n(`new Intl.DateTimeFormat(lang, { dateStyle: "medium" }).format(d)`)).toBe(1);
  });

  it("not a number's locale string, and not a comment", () => {
    expect(n(`const s = rowCount.toLocaleString(language);`)).toBe(0);
    expect(n(`const s = Math.round(n).toLocaleString();`)).toBe(0);
    expect(n(`// new Date(x).toLocaleString() is what RelativeTime replaces`)).toBe(0);
  });
});

describe("every screen shows a time through RelativeTime", () => {
  const files = sourceFiles(SRC);

  it("finds the sources, and the formatter formats times itself", () => {
    expect(files.length).toBeGreaterThan(500);
    expect(files).toContain(THE_FORMATTER);
    expect(count(THE_FORMATTER)).toBeGreaterThan(0);
  });

  it("lists only files that exist", () => {
    for (const file of [...Object.keys(NOT_YET_CONVERTED), ...Object.keys(NOT_A_TIME)]) {
      expect(existsSync(join(SRC, file)), `${file} is listed but does not exist`).toBe(true);
    }
  });

  it.each(
    files.filter((f) => f !== THE_FORMATTER && !(f in NOT_YET_CONVERTED) && !(f in NOT_A_TIME)),
  )("%s formats no time by hand", (file) => {
    const found = handFormattedTimes(readFileSync(join(SRC, file), "utf8"));
    expect(
      found,
      `${file} formats a time by hand; show it with <RelativeTime value={...} />:\n` +
        found.map((f) => `  line ${f.line}: ${f.text}`).join("\n"),
    ).toEqual([]);
  });

  it.each(Object.entries(NOT_YET_CONVERTED))(
    "%s holds no more than its %i hand-formatted times, and still some",
    (file, allowed) => {
      const now = count(file);
      expect(
        now,
        `${file} formats more times by hand than before; use RelativeTime`,
      ).toBeLessThanOrEqual(allowed);
      expect(
        now,
        now === 0
          ? `${file} is converted: remove it from NOT_YET_CONVERTED`
          : `${file} has fewer now: set its NOT_YET_CONVERTED count to ${now}`,
      ).toBe(allowed);
    },
  );

  it.each(Object.entries(NOT_A_TIME))("%s still needs its entry", (file, [allowed]) => {
    expect(count(file)).toBe(allowed);
  });
});
