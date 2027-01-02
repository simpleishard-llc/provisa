// Copyright (c) 2026 Kenneth Stott
// Canary: 4f8a2c61-9d37-4b05-b8e1-c3a7d6f2e914
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { test, expect, type Page } from "./coverage";
import type { Locator } from "@playwright/test";
import { addLateralEdge } from "./ontology-lateral-edge";

/**
 * REQ-2130: the Glossary page's Ontology View, against the real backend and its real meta views
 * (glossary_terms_meta with grounded, glossary_term_domains_meta, glossary_term_edges_meta,
 * glossary_term_refs_meta). Nothing is stubbed: the e2e config declares the pet store's and the
 * shelter's terms -- "personnel record" with "department" and "hire date" as its parts, "referral"
 * related to "clinic" and "specialty" -- and table registration derives a term per column.
 */

/** Every /data and /admin answer refused (status >= 400), whole: what a failure names. */
function recordRefusals(page: Page): string[] {
  const refused: string[] = [];
  page.on("response", async (r) => {
    const path = new URL(r.url()).pathname;
    if (r.status() < 400 || !/^\/(data|admin)\//.test(path)) return;
    const req = r.request();
    let body: string;
    try {
      body = await r.text();
    } catch (e) {
      body = `(body unreadable: ${String(e)})`;
    }
    refused.push(
      `${r.status()} ${req.method()} ${path} role=${req.headers()["x-provisa-role"] ?? "-"}` +
        `\n  sent: ${(req.postData() ?? "").slice(0, 600)}\n  answered: ${body.slice(0, 1200)}`,
    );
  });
  return refused;
}

/** ``locator`` comes into view, or the failure names every refused request on the way. */
async function shows(locator: Locator, refused: string[], timeout: number) {
  try {
    await expect(locator).toBeVisible({ timeout });
  } catch (e) {
    throw new Error(
      `${e instanceof Error ? e.message : String(e)}\n\nRefused requests (${refused.length}):\n` +
        (refused.join("\n") || "(none)"),
      { cause: e },
    );
  }
}

/** The view's legend entries, as drawn. */
async function legend(page: Page, stage: string): Promise<string[]> {
  return page.getByTestId(stage).locator(".p3d-legend span").allTextContents();
}

test.describe("the Glossary page's Ontology View, read from the meta domain", () => {
  // The first navigation compiles the admin chunk; the view's reads run once it is opened.
  test.setTimeout(180_000);

  test("opens in place of the term list, and draws the glossary's terms and domains", async ({
    page,
  }) => {
    const refused = recordRefusals(page);
    await page.goto("/context/ontology");
    await shows(page.getByTestId("glossary-search"), refused, 90_000);
    // Nothing of the view is read or drawn before it is opened.
    await expect(page.getByTestId("ontology-view")).toHaveCount(0);
    await page.getByTestId("glossary-ontology-toggle").click();
    await shows(page.locator('[data-testid="ontology-stage"][data-ready]'), refused, 60_000);
    await expect(page.getByTestId("glossary-list")).toHaveCount(0);

    // REQ-2141: a term's role is keyed with its marker.
    expect(await legend(page, "ontology-stage")).toEqual(
      expect.arrayContaining(["domain", "●property"]),
    );
    // The Terms dropdown: retired terms hidden until asked for.
    await expect(page.getByTestId("ontology-terms-menu")).toHaveText("Terms: 4 of 5");
    await page.getByTestId("ontology-terms-menu").click();
    const chosen = (value: string) => page.getByTestId(`ontology-terms-menu-option-${value}`);
    await expect(chosen("draft")).toHaveAttribute("data-combobox-active", "true");
    await expect(chosen("deprecated")).toHaveAttribute("data-combobox-active", "true");
    await expect(chosen("retired")).not.toHaveAttribute("data-combobox-active");
    await page.keyboard.press("Escape");

    // The data layer, off by default, adds the bound columns' tables.
    await expect(page.getByTestId("ontology-layers-menu")).toHaveText("Layers: Domains, Columns");
    await page.getByTestId("ontology-layers-menu").click();
    await page.getByTestId("ontology-layers-menu-option-data").click();
    await page.keyboard.press("Escape");
    // In the Ontology View a table is a table (a cylinder), whether or not a product holds it.
    await expect.poll(() => legend(page, "ontology-stage")).toContain("table");
  });

  for (const width of [1280, 1900]) {
    test(`the edge-type filter lists each type the demo's terms are joined by, at ${width}`, async ({
      page,
    }, testInfo) => {
      const refused = recordRefusals(page);
      await page.setViewportSize({ width, height: 900 });
      await page.goto("/context/ontology");
      await shows(page.getByTestId("glossary-search"), refused, 90_000);
      await page.getByTestId("glossary-ontology-toggle").click();
      await shows(page.locator('[data-testid="ontology-stage"][data-ready]'), refused, 60_000);

      await page.getByTestId("ontology-filter-edge-type").click();
      for (const type of ["PART_OF", "KIND_OF", "SYNONYM_OF", "VALID_VALUE_OF", "DERIVED_FROM"])
        await expect(page.getByTestId(`ontology-filter-edge-type-option-${type}`)).toBeVisible();
      await page.screenshot({ path: testInfo.outputPath(`edge-types-${width}.png`) });
    });
  }

  test("Taxonomy keeps the is-a and part-of edges, and the view expands", async ({ page }) => {
    // An edge type for Taxonomy to leave out, whatever types the config's terms are joined by:
    // were its two types every type there is, the filter would rightly say "All edge types".
    const removeLateralEdge = await addLateralEdge(page.request);
    try {
      const refused = recordRefusals(page);
      await page.goto("/context/ontology");
      await shows(page.getByTestId("glossary-search"), refused, 90_000);
      await page.getByTestId("glossary-ontology-toggle").click();
      await shows(page.locator('[data-testid="ontology-stage"][data-ready]'), refused, 60_000);

      await page.getByTestId("ontology-preset").getByText("Taxonomy", { exact: true }).click();
      // The preset chooses its two edge types; the filter says so on one line.
      await expect(page.getByTestId("ontology-filter-edge-type")).toHaveText(/2/);
      await page.getByTestId("ontology-filter-edge-type").click();
      await expect(page.getByTestId("ontology-filter-edge-type-option-PART_OF")).toBeVisible();
      await page.keyboard.press("Escape");

      await page.getByTestId("ontology-expand").click();
      await shows(page.locator('[data-testid="graph3d-stage"][data-ready]'), refused, 60_000);
      await expect(
        page.getByTestId("graph3d-modal").getByRole("heading", { name: "Ontology", exact: true }),
      ).toBeVisible();
    } finally {
      await removeLateralEdge();
    }
  });

  test("the graph's address opens it as it stands for another reader, and Back undoes a choice", async ({
    page,
    browser,
  }) => {
    const refused = recordRefusals(page);
    await page.goto("/context/ontology");
    await shows(page.getByTestId("glossary-search"), refused, 90_000);
    await page.getByTestId("glossary-ontology-toggle").click();
    await shows(page.locator('[data-testid="ontology-stage"][data-ready]'), refused, 60_000);
    await expect(page).toHaveURL(/panel=graph.*g\.preset=ontology/);
    await page.getByTestId("ontology-preset").getByText("Taxonomy", { exact: true }).click();
    await expect(page).toHaveURL(/g\.preset=taxonomy/);
    await page.getByTestId("ontology-dimension").getByText("2D", { exact: true }).click();
    await expect(page).toHaveURL(/g\.view=2d/);
    const link = page.url();

    // A browser of its own, holding none of the first one's settings.
    const context = await browser.newContext();
    const other = await context.newPage();
    await other.goto(link);
    const on = (view: Page, control: string, name: string) =>
      view.getByTestId(`ontology-${control}`).getByRole("radio", { name, exact: true });
    await expect(on(other, "dimension", "2D")).toBeChecked({ timeout: 90_000 });
    await expect(on(other, "preset", "Taxonomy")).toBeChecked();
    expect(other.url()).toBe(link);
    // A value no graph has is refused by name, and the address is left as it is.
    const wrong = link.replace("g.view=2d", "g.view=4d");
    await other.goto(wrong);
    await expect(other.getByTestId("ontology-link-refused")).toContainText(
      "g.view cannot be “4d”",
      {
        timeout: 90_000,
      },
    );
    expect(other.url()).toBe(wrong);
    await context.close();

    await page.goBack();
    await expect(on(page, "dimension", "3D")).toBeChecked();
    await expect(on(page, "preset", "Taxonomy")).toBeChecked();
    await page.goBack();
    await expect(on(page, "preset", "Ontology")).toBeChecked();
  });
});
