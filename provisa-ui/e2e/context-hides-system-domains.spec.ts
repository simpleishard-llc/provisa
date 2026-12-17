// Copyright (c) 2026 Kenneth Stott
// Canary: e4a7c2d8-1b9f-4e53-9c06-7f2b8d3a5e91
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import type { Page, Response } from "@playwright/test";
import { test, expect } from "./coverage";

/**
 * REQ-2277 (amended 2026-12-16): on Context > Ontology, Provisa's system domains (meta, ops,
 * ontology, entities) are not shown. Against the real backend: the navbar Domains picker lists no
 * System group and none of them, the term list is read narrowed to the other domains, and no term
 * it lists is one of a system domain only. A Data page keeps the System group.
 *
 * Beside the list, the page reads every term the viewer can read, unnarrowed (REQ-2277 rule 9: it
 * says why a term a link names is not listed). That read follows the list's, and none of its terms
 * of a system domain only is a row of the list.
 */

const SYSTEM = new Set(["entities", "meta", "ontology", "ops"]);

interface Term {
  id: number;
  name: string;
  domains: string[];
}

interface TermRead {
  /** The order the read was answered in. */
  at: number;
  domains: string[];
  terms: Term[];
}

/** Every read of the term list from now on: the domains it asked for and the terms answered. */
function watchTermReads(page: Page): TermRead[] {
  const reads: TermRead[] = [];
  let answered = 0;
  page.on("response", async (r: Response) => {
    const url = new URL(r.url());
    if (url.pathname !== "/admin/glossary/terms" || r.request().method() !== "GET" || !r.ok())
      return;
    const at = answered++;
    let terms: Term[];
    try {
      terms = (await r.json()) as Term[];
    } catch {
      return;
    }
    reads.push({ at, domains: url.searchParams.getAll("domains"), terms });
    reads.sort((a, b) => a.at - b.at);
  });
  return reads;
}

test.describe("Context > Ontology shows no system domain", () => {
  test.setTimeout(180_000);

  test("the picker lists no System group and the term list none of their terms", async ({
    page,
  }) => {
    const reads = watchTermReads(page);
    await page.goto("/context/ontology");
    await expect(page.getByTestId("glossary-search")).toBeVisible({ timeout: 90_000 });
    await expect(page.locator('[data-testid^="glossary-item-"]').first()).toBeVisible({
      timeout: 60_000,
    });
    await expect.poll(() => reads.length, { timeout: 60_000 }).toBeGreaterThan(0);

    await page.getByTestId("navbar-domain-trigger").click();
    await expect(page.locator('input[data-testid^="navbar-domain-item-"]').first()).toBeVisible({
      timeout: 30_000,
    });
    await expect(page.getByTestId("navbar-domain-system-label")).toHaveCount(0);
    await expect(page.getByTestId("navbar-domain-system-divider")).toHaveCount(0);
    for (const id of SYSTEM)
      await expect(page.locator(`[data-testid="navbar-domain-item-${id}"]`)).toHaveCount(0);
    await page.screenshot({ path: test.info().outputPath("ontology-domains-picker.png") });
    await page.keyboard.press("Escape");

    const ofSystemOnly = (read: TermRead) =>
      read.terms.filter(
        (term) => term.domains.length > 0 && term.domains.every((d) => SYSTEM.has(d)),
      );
    // The first read is the list's, narrowed to the other domains: read asking for no narrowing, it
    // would take theirs too.
    expect(reads[0].domains.length, "the term list read with no narrowing").toBeGreaterThan(0);
    for (const read of reads.filter((r) => r.domains.length > 0)) {
      expect(read.domains.filter((d) => SYSTEM.has(d))).toEqual([]);
      expect(ofSystemOnly(read).map((term) => `${term.name} ${term.domains.join(",")}`)).toEqual(
        [],
      );
    }
    // The readable terms (rule 9): a term of a system domain only is no row of the list.
    for (const read of reads.filter((r) => r.domains.length === 0))
      for (const term of ofSystemOnly(read))
        await expect(page.getByTestId(`glossary-item-${term.id}`)).toHaveCount(0);
  });

  test("a Data page keeps the System group", async ({ page }) => {
    await page.goto("/tables");
    await page.getByTestId("navbar-domain-trigger").click({ timeout: 90_000 });
    await expect(page.getByTestId("navbar-domain-system-label")).toBeVisible({ timeout: 30_000 });
  });
});
