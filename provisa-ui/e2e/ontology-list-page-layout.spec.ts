// Copyright (c) 2026 Kenneth Stott
// Canary: e7285c3d-175d-4e66-b593-43d03ec6f94f
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277 (amended 2026-12-23, THE ONTOLOGY PAGE IS A LIST PAGE), drawn at 1280 and 1900 wide over
// 2,000 terms: with no term open the list fills the page, its filters in one line above it; a term
// opens in the panel and the list narrows to the names; beside Polly nothing is pushed off the
// window; closing the panel finds the list at the page and the scroll it was left at. The graph, the
// imports and Suggest open from the same page. The terms are the routes' answers.

import type { Page } from "@playwright/test";
import { test, expect } from "./coverage";

test.describe.configure({ timeout: 180_000 });

const SHOTS = process.env.PROVISA_RENDER_DIR;
const TERMS = 2000;
const WORDS = ["net revenue", "customer", "beneficial owner", "order line amount", "churn"];
const STATUSES = ["approved", "draft", "approved", "deprecated", "retired"];

const terms = Array.from({ length: TERMS }, (_, i) => {
  const kind = i % 3; // a Property, a Class, a Concept
  return {
    id: i + 1,
    name: `${WORDS[i % WORDS.length]} ${String(i + 1).padStart(4, "0")}`,
    definition:
      i % 7 === 6
        ? null
        : "What the business means by it, in a sentence long enough to be cut where the window is " +
          "narrow, so that a row keeps to one line of it.\nA second line, read in the panel.",
    calculation_method: null,
    is_abstract: kind === 2,
    deprecated: STATUSES[i % 5] === "deprecated",
    ref_count: kind === 0 ? 1 + (i % 4) : 0,
    table_count: kind === 1 ? 1 : 0,
    related_to: 0,
    identity_gap: false,
    export_excluded: false,
    retired: STATUSES[i % 5] === "retired",
    grounding: kind === 2 ? "not_grounded" : "grounded",
    agent_visible: true,
    domains: ["pet-store"],
    findings: i % 10 === 0 ? 1 : 0,
    status: STATUSES[i % 5],
    status_reason: null,
    status_by: null,
    retire_on: null,
    grounded_to:
      kind === 2
        ? null
        : {
            table_id: 1,
            table_name: "customer_order_lines",
            alias: null,
            domain_id: "pet-store",
            column_name: kind === 0 ? "net_amount" : null,
            column_alias: null,
          },
    relationships: i % 6,
  };
});

const related = (id: number) => (id % TERMS) + 1;
const detailOf = (id: number) => ({
  ...terms[id - 1],
  refs: [],
  command_refs: [],
  edges_out: [
    {
      term_id: related(id),
      rel_type: "RELATED_TO",
      name: terms[related(id) - 1].name,
      domains: [],
    },
  ],
  edges_in: [],
  uncovered: [],
  table_relationships: [],
  edges_rejected: [],
  experts: [],
  tags: [],
  pending_on: [],
  grounding_metrics: [],
  iri: null,
  entity: null,
  can_make_entity: false,
  definition_generated: false,
  measured_by: [],
  curatable: true,
});

/** How often the list and a term's detail were read. */
async function stubTerms(page: Page) {
  const reads = { list: 0, detail: 0 };
  await page.route(
    (url) => url.pathname === "/admin/glossary/terms",
    (route) => {
      reads.list += 1;
      return route.fulfill({ json: terms });
    },
  );
  await page.route(/\/admin\/glossary\/terms\/\d+$/, (route) => {
    reads.detail += 1;
    const id = Number(new URL(route.request().url()).pathname.split("/").at(-1));
    return route.fulfill({ json: detailOf(id) });
  });
  // The panel's own reads of an answered term, and Polly's: configured, so she opens.
  await page.route(/\/admin\/glossary\/terms\/\d+\/applied-history$/, (route) =>
    route.fulfill({ json: { retired_in: null, as_of: null, columns: [], tables: [] } }),
  );
  await page.route(/\/admin\/glossary\/terms\/\d+\/tables$/, (route) =>
    route.fulfill({ json: [] }),
  );
  await page.route(/\/admin\/glossary\/terms\/\d+\/class-properties$/, (route) =>
    route.fulfill({ json: { classes: [], properties: [], refers_to: [], referred_to_by: [] } }),
  );
  await page.route(/\/admin\/reference-library\/terms\/\d+\/citations$/, (route) =>
    route.fulfill({ json: { citations: [] } }),
  );
  await page.route(/\/admin\/reference-library\/terms\/\d+\/defined$/, (route) =>
    route.fulfill({ json: { sections: [] } }),
  );
  await page.route("**/admin/mcp/chat/status", (route) =>
    route.fulfill({ json: { configured: true, reason: "" } }),
  );
  return reads;
}

const overflow = (page: Page) =>
  page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);

async function shot(page: Page, name: string) {
  if (SHOTS) await page.screenshot({ path: `${SHOTS}/${name}.png` });
}

/** A command of the page's head, in its row or in the row's (...) menu where the row is short. */
async function command(page: Page, testId: string) {
  const button = page.getByTestId(testId);
  if (!(await button.isVisible())) await page.getByTestId("page-actions-more").click();
  await expect(button).toBeVisible();
  return button;
}

/** The scroller the list's rows move in. */
const scroller = (page: Page) => page.locator(".split-pane__list .table-scroll");

for (const width of [1280, 1900]) {
  test(`the Ontology page is a list page at ${width}px`, async ({ page }) => {
    const reads = await stubTerms(page);
    await page.setViewportSize({ width, height: 900 });
    await page.goto("/context/ontology");
    const list = page.getByTestId("glossary-list");
    await expect(page.getByTestId("glossary-item-1")).toBeVisible({ timeout: 90_000 });
    expect(reads.detail, "the list reads no term by itself").toBe(0);

    // No term open: every column, the whole width, the filters in one line above.
    await expect(list.getByRole("columnheader")).toHaveCount(5);
    await expect(page.getByTestId("glossary-panel-panel")).toHaveCount(0);
    const pane = (await page.getByTestId("glossary-panel").boundingBox())!;
    expect((await list.boundingBox())!.width).toBeGreaterThan(pane.width - 8);
    const filters = (await page.getByTestId("glossary-filters").boundingBox())!;
    expect(filters.height, "one line of filters").toBeLessThan(48);
    expect(filters.y + filters.height).toBeLessThanOrEqual(pane.y + 1);
    expect(pane.y + pane.height, "the list fills to the bottom").toBeGreaterThan(820);
    expect(await overflow(page)).toBeLessThanOrEqual(0);
    await shot(page, `list-${width}`);

    // A term picked far down the second page of the list, scrolled to.
    await page.getByTestId("glossary-terms-pager").getByRole("button", { name: "2" }).click();
    const row = page.getByTestId("glossary-item-90");
    await row.scrollIntoViewIfNeeded();
    const left = await scroller(page).evaluate((e) => e.scrollTop);
    expect(left).toBeGreaterThan(0);
    await row.click();
    await expect(page.getByTestId("glossary-panel-title")).toContainText(terms[89].name);
    await expect(page.getByTestId("glossary-detail")).toBeVisible();
    await expect(list.getByRole("columnheader")).toHaveCount(1);
    await expect(row).toBeInViewport();
    await expect(page).toHaveURL(/term=90/);
    expect(await overflow(page)).toBeLessThanOrEqual(0);
    await shot(page, `term-${width}`);

    // A related term opens in the panel, and the panel leads back.
    await page.getByTestId("glossary-detail").getByText(terms[90].name).first().click();
    await expect(page.getByTestId("glossary-panel-title")).toContainText(terms[90].name);
    await expect(page).toHaveURL(/term=91/);
    await shot(page, `related-${width}`);
    await page.getByTestId("glossary-back-to-term").click();
    await expect(page.getByTestId("glossary-panel-title")).toContainText(terms[89].name);
    await expect(page).toHaveURL(/term=90/);

    // Beside Polly.
    await page.getByTestId("chat-panel-toggle").click();
    await expect(page.getByTestId("chat-panel")).toBeVisible();
    await expect(page.getByTestId("glossary-panel-title")).toBeVisible();
    expect(await overflow(page)).toBeLessThanOrEqual(0);
    await shot(page, `term-polly-${width}`);
    await page.getByTestId("glossary-panel-panel").press("Escape");
    await expect(page.getByTestId("glossary-panel-panel")).toHaveCount(0);
    await expect(list).toBeVisible();
    expect(await overflow(page)).toBeLessThanOrEqual(0);
    // A column that gives way takes its cells with it, and every row keeps to its one line.
    const drawn = await list.evaluate((table) => {
      const shown = (cells: Iterable<Element>) =>
        [...cells].filter((c) => (c as HTMLElement).offsetWidth > 0).length;
      const rows = [...table.querySelectorAll<HTMLTableRowElement>("tbody tr")];
      return {
        heads: shown(table.querySelectorAll("thead th")),
        cells: shown(rows[0].cells),
        tallest: Math.max(...rows.map((r) => r.offsetHeight)),
      };
    });
    expect(drawn.cells).toBe(drawn.heads);
    expect(drawn.tallest).toBeLessThan(60);
    await shot(page, `list-polly-${width}`);
    await page.getByTestId("chat-panel-close").click();
    await expect(page.getByTestId("chat-panel")).toHaveCount(0);

    // The full list again, where it was left.
    await expect(list.getByRole("columnheader")).toHaveCount(5);
    await expect(page.getByTestId("glossary-item-90")).toBeInViewport();
    expect(Math.abs((await scroller(page).evaluate((e) => e.scrollTop)) - left)).toBeLessThan(80);

    // The page's other views and Suggest; Context Health is in the left menu, not here.
    await (await command(page, "glossary-generate-menu")).click();
    await expect(page.getByTestId("glossary-health-link")).toHaveCount(0);
    await expect(page.getByTestId("glossary-find-terms-btn")).toBeVisible();
    await page.keyboard.press("Escape");
    await (await command(page, "glossary-imports-btn")).click();
    await expect(list).toHaveCount(0);
    expect(await overflow(page)).toBeLessThanOrEqual(0);
    await shot(page, `imports-${width}`);
    await (await command(page, "glossary-imports-btn")).click();
    await expect(list).toBeVisible();
    await (await command(page, "glossary-ontology-toggle")).click();
    await expect(list).toHaveCount(0);
    await page.waitForTimeout(1500);
    await shot(page, `graph-${width}`);
  });
}
