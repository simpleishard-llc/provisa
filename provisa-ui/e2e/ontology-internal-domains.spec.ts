// Copyright (c) 2026 Kenneth Stott
// Canary: 2c7e5b19-4a86-4f3d-9e01-b8d6f4a2c735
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
 * REQ-2143 (amended 2026-12-07, NO INTERNAL DOMAINS): the Ontology View never reads the internal
 * domains (meta, ops, ontology, entities) or their tables, columns and products, at any layer and
 * with the rest of the model shown -- on the Ontology page, and in a term's graph expanded with the
 * rest of the model. Against the real backend: every answer to the view's own reads (its
 * Ontology, OntologyCount and OntologyHop queries) is judged, and the view is drawn at 1280 and
 * 1900 wide.
 */

const INTERNAL = new Set(["entities", "meta", "ontology", "ops"]);

/** Every element of an answer of the view's reads that is in an internal domain, by its path. */
function internalIn(value: unknown, path: string, found: string[]): void {
  if (Array.isArray(value)) {
    value.forEach((v, i) => internalIn(v, `${path}[${i}]`, found));
    return;
  }
  if (value === null || typeof value !== "object") return;
  const row = value as Record<string, unknown>;
  if (typeof row.domainId === "string" && INTERNAL.has(row.domainId))
    found.push(`${path}: ${JSON.stringify(row).slice(0, 200)}`);
  for (const [k, v] of Object.entries(row)) internalIn(v, `${path}.${k}`, found);
}

/** The view's own reads answered from now on, each judged for internal domains. */
function watchReads(page: Page): { reads: number; internal: string[] } {
  const seen = { reads: 0, internal: [] as string[] };
  page.on("response", async (r: Response) => {
    if (new URL(r.url()).pathname !== "/data/graphql" || !r.ok()) return;
    const sent = r.request().postData() ?? "";
    if (!/query Ontology(Count|Hop\d+)?\b/.test(sent)) return;
    let body: unknown;
    try {
      body = await r.json();
    } catch {
      return;
    }
    seen.reads += 1;
    internalIn((body as { data?: unknown }).data, "data", seen.internal);
  });
  return seen;
}

/** Every layer the view's Layers menu offers, turned on. */
async function everyLayer(page: Page, view: string) {
  await page.getByTestId(`${view}-layers-menu`).click();
  const options = page.locator(`[data-testid^="${view}-layers-menu-option-"]`);
  await expect(options.first()).toBeVisible({ timeout: 30_000 });
  for (let i = 0; i < (await options.count()); i++) {
    const option = options.nth(i);
    if ((await option.getAttribute("data-combobox-active")) !== "true") await option.click();
  }
  await page.keyboard.press("Escape");
}

/** The view drawn ``width`` wide, in 3D (its stage ready) or 2D (its lanes), and kept as a
 * picture. */
async function drawAt(page: Page, width: number, name: string, view: string) {
  await page.setViewportSize({ width, height: 900 });
  const drawn = `[data-testid="${view}-stage"][data-ready], [data-testid="${view}-lanes"]`;
  await expect(page.locator(drawn).first()).toBeVisible({ timeout: 60_000 });
  await page.screenshot({ path: test.info().outputPath(`${name}-${width}.png`) });
}

test.describe("the Ontology View draws no internal domain", () => {
  test.setTimeout(240_000);

  test("on the Ontology page, every layer on", async ({ page }) => {
    const seen = watchReads(page);
    await page.goto("/context/ontology");
    await expect(page.getByTestId("glossary-search")).toBeVisible({ timeout: 90_000 });
    await page.getByTestId("glossary-ontology-toggle").click();
    await expect(page.locator('[data-testid="ontology-stage"][data-ready]')).toBeVisible({
      timeout: 60_000,
    });
    await everyLayer(page, "ontology");
    await expect.poll(() => seen.reads).toBeGreaterThan(1);
    for (const width of [1280, 1900]) await drawAt(page, width, "ontology-page", "ontology");
    expect(seen.internal).toEqual([]);
  });

  test("in a term's graph expanded, the rest of the model shown", async ({ page, request }) => {
    const res = await request.get(`/admin/glossary/terms?q=${encodeURIComponent("species")}`);
    expect(res.ok()).toBe(true);
    const term = ((await res.json()) as { id: number; name: string }[]).find(
      (t) => t.name === "species",
    );
    if (!term) throw new Error('no glossary term "species"');
    const seen = watchReads(page);
    await page.goto(`/context/ontology?term=${term.id}`);
    await page.getByTestId("glossary-term-dag-snippet").scrollIntoViewIfNeeded({ timeout: 90_000 });
    await page.getByTestId("glossary-term-dag-expand").click({ timeout: 60_000 });
    await expect(page.getByRole("dialog", { name: "species: graph" })).toBeVisible({
      timeout: 60_000,
    });
    // The checkbox's input is drawn by its label: the label is what the reader clicks.
    await page.getByText("Show the rest of the model", { exact: true }).click({ timeout: 60_000 });
    await expect(page.getByTestId("graph3d-rest")).toBeChecked();
    // A term's graph opens in 2D, as its inline graph does (maintainer 2026-12-21), and the Layers
    // control is 3D's: the reader turns it to 3D to turn every layer on.
    await page.getByTestId("graph3d-dimension").getByText("3D", { exact: true }).click();
    await everyLayer(page, "graph3d");
    await expect.poll(() => seen.reads).toBeGreaterThan(1);
    for (const width of [1280, 1900]) await drawAt(page, width, "term-graph-rest", "graph3d");
    expect(seen.internal).toEqual([]);
  });
});
