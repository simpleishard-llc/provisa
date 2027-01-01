// Copyright (c) 2026 Kenneth Stott
// Canary: 1e4657b2-434c-4ad7-a42b-b5061bbbf5b6
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277 rule 13 (row pattern): every status is drawn by the one StatusBadge
// (components/StatusBadge.tsx), which may carry a count. This guard reads every component's TSX
// (statusBadgeRules.ts): no other file declares a StatusBadge, and a raw Mantine <Badge> that draws
// a status fails. NOT_YET_CONVERTED holds the files that still drew one when the rule came in, with
// how many; the list only shrinks, so a new raw status badge fails, and a converted one must be
// taken off it.

import { describe, it, expect } from "vitest";
import { readFileSync, readdirSync, statSync } from "node:fs";
import { join, relative, resolve } from "node:path";
import { declaresStatusBadge, rawStatusBadges } from "./statusBadgeRules";

const SRC = resolve(__dirname, "../..");
const SHARED = "components/StatusBadge.tsx";

/** Raw status badges left from before the rule, per file. Lower a count, or remove the file, as
 * each is converted to StatusBadge; never add one. */
const NOT_YET_CONVERTED: Readonly<Record<string, number>> = {
  "components/EnvSwitcher.tsx": 2,
  "components/TagCitations.tsx": 1,
  // REQ-2277 rule 15's header landed on main beside this rule, with its own raw status chip.
  "components/WorkSurfaceHeader.tsx": 1,
  "components/admin/AiModelsTab.tsx": 2,
  "components/admin/BillingTab.tsx": 1,
  "components/admin/CacheManager.tsx": 1,
  "components/admin/EmbeddedColumns.tsx": 1,
  "components/admin/EnvironmentRow.tsx": 2,
  "components/admin/MailPlatformsSection.tsx": 1,
  "components/admin/McpServerTab.tsx": 1,
  "components/admin/MergeRequestsPanel.tsx": 1,
  "components/admin/SyntheticDatasetsPanel.tsx": 1,
  "components/admin/TermReviewQueue.tsx": 3,
  "components/admin/ontologyImport/AlignmentRow.tsx": 1,
  "components/admin/ontologyImport/ImportReviewPanel.tsx": 1,
  "pages/CommandsPage.tsx": 1,
  "pages/RequestsPage.tsx": 2,
  "pages/SourcesPage.tsx": 1,
  "pages/TablesPage.tsx": 1,
  "pages/context/EntityPanel.tsx": 1,
  "pages/data-products/ProductSyncStatus.tsx": 1,
  "pages/data-products/dataProductDq.tsx": 1,
  "pages/data-products/tabs/QualityTab.tsx": 1,
  "pages/data-products/tabs/RequestsTab.tsx": 1,
  "pages/library/LibraryDetail.tsx": 1,
  "pages/sources/CodeHostPanel.tsx": 1,
  "pages/sources/SourceTablesList.tsx": 1,
  "pages/tables/ColumnGlossaryHover.tsx": 1,
  "pages/tables/ProfileClassificationsModal.tsx": 2,
  "pages/tables/ProfileConstraintsModal.tsx": 2,
  "pages/tables/TableAccessPanel.tsx": 1,
  "pages/tables/modeling/ModelReview.tsx": 1,
};

function componentFiles(dir: string): string[] {
  const out: string[] = [];
  for (const name of readdirSync(dir)) {
    const p = join(dir, name);
    if (statSync(p).isDirectory()) {
      if (name !== "__tests__" && name !== "node_modules") out.push(...componentFiles(p));
    } else if (name.endsWith(".tsx") && !name.includes(".test.")) {
      out.push(relative(SRC, p));
    }
  }
  return out;
}

const sources = componentFiles(SRC).map((file) => ({
  file,
  source: readFileSync(join(SRC, file), "utf8"),
}));

describe("the status badge rules fail what they are meant to fail", () => {
  it("a raw badge that draws a status, by its props or its children", () => {
    expect(
      rawStatusBadges(`const x = <Badge color={STATE_COLOR[r.state]}>{r.state}</Badge>;`),
    ).toHaveLength(1);
    expect(
      rawStatusBadges(`const x = <Badge color="gray">{t("x.status_draft")}</Badge>;`),
    ).toHaveLength(1);
    expect(rawStatusBadges(`const x = <Badge data-status={s} />;`)).toHaveLength(1);
    expect(
      rawStatusBadges(`const x = <Badge color="gray">{t("tablesPage.withdrawn")}</Badge>;`),
    ).toHaveLength(1);
  });

  it("not a badge that draws no status, nor a statement, nor another component", () => {
    expect(rawStatusBadges(`const x = <Badge color="blue">{d.kind}</Badge>;`)).toEqual([]);
    expect(
      rawStatusBadges(`const x = <Badge color="red">{t("sql.statementFailed")}</Badge>;`),
    ).toEqual([]);
    expect(rawStatusBadges(`const x = <BadgeGroup status={s} />;`)).toEqual([]);
    expect(
      rawStatusBadges(`const x = <StatusBadge status="live" label="Live" tone="ok" />;`),
    ).toEqual([]);
  });

  it("reads each badge as its own element, a prop's arrow function included", () => {
    const src =
      `<Badge onClick={() => go(a > b)} color="blue">{n}</Badge>` +
      `<Badge color="red">{t("x.status_failed")}</Badge>`;
    expect(rawStatusBadges(src)).toHaveLength(1);
  });

  it("ends a badge at its own tag, past an apostrophe in a comment between its props", () => {
    const chip = (comment: string) =>
      `<Badge rightSection={<X ${comment}\n onClick={go} />}>{f}</Badge>;\nconst s = state.edits;`;
    expect(rawStatusBadges(chip("// this list's own"))).toEqual([]);
    expect(rawStatusBadges(chip("/* this list's own */"))).toEqual([]);
    expect(
      rawStatusBadges(`<Badge\n// the row's own\ncolor="red">{t("x.status_failed")}</Badge>`),
    ).toHaveLength(1);
  });

  it("a component declared as StatusBadge", () => {
    expect(declaresStatusBadge(`export function StatusBadge({ status }) {}`)).toBe(true);
    expect(declaresStatusBadge(`const StatusBadge = () => null;`)).toBe(true);
    expect(declaresStatusBadge(`export function ProductStatusBadge() {}`)).toBe(false);
    expect(declaresStatusBadge(`import { StatusBadge } from "../StatusBadge";`)).toBe(false);
  });
});

describe("every status is drawn by the one StatusBadge (REQ-2277 rule 13)", () => {
  it("reads the component files", () => {
    expect(sources.length).toBeGreaterThan(100);
    expect(sources.some(({ file }) => file === SHARED)).toBe(true);
  });

  it("no file but the shared one declares a StatusBadge", () => {
    const declaring = sources
      .filter(({ source }) => declaresStatusBadge(source))
      .map((s) => s.file);
    expect(declaring).toEqual([SHARED]);
  });

  it("no new raw status badge, and the not-yet-converted list only shrinks", () => {
    const found: Record<string, number> = {};
    for (const { file, source } of sources) {
      if (file === SHARED) continue;
      const n = rawStatusBadges(source).length;
      if (n > 0) found[file] = n;
    }
    expect(found).toEqual(NOT_YET_CONVERTED);
  });
});
