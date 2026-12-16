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
 */

const SYSTEM = new Set(["entities", "meta", "ontology", "ops"]);

interface TermRead {
  domains: string[];
  terms: { name: string; domains: string[] }[];
}

/** Every read of the term list from now on: the domains it asked for and the terms answered. */
function watchTermReads(page: Page): TermRead[] {
  const reads: TermRead[] = [];
  page.on("response", async (r: Response) => {
    const url = new URL(r.url());
    if (url.pathname !== "/admin/glossary/terms" || r.request().method() !== "GET" || !r.ok())
      return;
    let terms: { name: string; domains: string[] }[];
    try {
      terms = (await r.json()) as { name: string; domains: string[] }[];
    } catch {
      return;
    }
    reads.push({ domains: url.searchParams.getAll("domains"), terms });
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

    for (const read of reads) {
      // Narrowed to the other domains: a read asking for no narrowing would take theirs too.
      expect(read.domains.length, "the term list read with no narrowing").toBeGreaterThan(0);
      expect(read.domains.filter((d) => SYSTEM.has(d))).toEqual([]);
      const ofSystemOnly = read.terms.filter(
        (term) => term.domains.length > 0 && term.domains.every((d) => SYSTEM.has(d)),
      );
      expect(ofSystemOnly.map((term) => `${term.name} ${term.domains.join(",")}`)).toEqual([]);
    }
  });

  test("a Data page keeps the System group", async ({ page }) => {
    await page.goto("/tables");
    await page.getByTestId("navbar-domain-trigger").click({ timeout: 90_000 });
    await expect(page.getByTestId("navbar-domain-system-label")).toBeVisible({ timeout: 30_000 });
  });
});
