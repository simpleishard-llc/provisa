// Copyright (c) 2026 Kenneth Stott
// Canary: b0f8bbac-b1f0-453b-918a-0bf1ed6c3dec
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277 (amended 2026-12-24, ONE FILTER, THEN PILLS): on Data Products and the Ontology the
// filter, the status pills and To review stand on one line of the header, clear of the title and
// the actions, at 1280 and 1900 wide, in English and in German, with every status and To review
// counted. The rows are the routes' answers.

import type { Page } from "@playwright/test";
import { test, expect } from "./coverage";

test.describe.configure({ timeout: 240_000 });

const SHOTS = process.env.PROVISA_RENDER_DIR;
const COUNT = 128;
const PRODUCT_STATUSES = ["draft", "live", "deprecated", "retired"];
const TERM_STATUSES = ["draft", "approved", "deprecated", "retired"];

const products = Array.from({ length: COUNT }, (_, i) => ({
  id: `product_${String(i + 1).padStart(3, "0")}`,
  domainId: "pet-store",
  name: `Product ${i + 1}`,
  teamRole: null,
  purpose: "What the product is for, in a sentence.",
  limitations: "",
  usage: "",
  version: null,
  status: PRODUCT_STATUSES[i % 4],
  statusReason: null,
  retireOn: null,
  successorId: null,
  support: null,
  supportContact: null,
  customProperties: null,
  createdAt: "2026-12-01T00:00:00Z",
  owners: [],
}));

const terms = Array.from({ length: COUNT }, (_, i) => ({
  id: i + 1,
  name: `term ${String(i + 1).padStart(3, "0")}`,
  definition: "What the business means by it.",
  calculation_method: null,
  is_abstract: false,
  deprecated: TERM_STATUSES[i % 4] === "deprecated",
  ref_count: 1,
  table_count: 0,
  related_to: 0,
  identity_gap: false,
  export_excluded: false,
  retired: TERM_STATUSES[i % 4] === "retired",
  grounding: "not_grounded",
  agent_visible: true,
  domains: ["pet-store"],
  findings: i % 2,
  status: TERM_STATUSES[i % 4],
  status_reason: null,
  status_by: null,
  retire_on: null,
  grounded_to: null,
  relationships: 0,
}));

async function stub(page: Page) {
  await page.route(
    (url) => url.pathname === "/admin/glossary/terms",
    (route) => route.fulfill({ json: terms }),
  );
  await page.route("**/data/graphql", (route) => {
    const { query } = route.request().postDataJSON() as { query: string };
    // The product list: the one read of the products' limitations with no product open.
    return query.includes("data_products") && query.includes("limitations")
      ? route.fulfill({ json: { data: { data_products: products } } })
      : route.fallback();
  });
  await page.route("**/admin/graphql", (route) => {
    const body = route.request().postDataJSON() as { operationName?: string };
    if (body.operationName !== "DataProductFindingsQuery") return route.fallback();
    return route.fulfill({
      json: {
        data: {
          dataProductFindings: products
            .filter((_, i) => i % 2 === 1)
            .map((p) => ({
              __typename: "DataProductFindings",
              productId: p.id,
              findings: [
                {
                  __typename: "DataProductFinding",
                  kind: "no_owner",
                  code: "data_product.finding.no_owner",
                  message: "",
                  params: {},
                },
              ],
            })),
        },
      },
    });
  });
}

const PAGES = [
  { route: "/data-products", counts: "data-products-counts", row: "data-products-row-product_001" },
  { route: "/context/ontology", counts: "glossary-counts", row: "glossary-item-1" },
];

for (const locale of ["en-US", "de-DE"]) {
  test.describe(locale, () => {
    test.use({ locale });
    for (const width of [1280, 1900])
      for (const { route, counts, row } of PAGES)
        test(`${route} holds its filter and pills on one line at ${width}px`, async ({ page }) => {
          await stub(page);
          await page.setViewportSize({ width, height: 900 });
          await page.goto(route);
          await expect(page.getByTestId(row)).toBeVisible({ timeout: 90_000 });
          const toReview = page.getByTestId(`${counts}-to-review`);
          await expect(toReview).toContainText("64");
          const shot = async (state: string) => {
            if (SHOTS)
              await page.screenshot({
                path: `${SHOTS}/${route.slice(1).replaceAll("/", "-")}-${locale}-${width}-${state}.png`,
              });
          };
          await shot("off");
          const m = await page.evaluate((id) => {
            const head = document.querySelector(".page-header")!;
            const box = (el: Element | null) => {
              const r = el?.getBoundingClientRect();
              return r === undefined || r.width === 0
                ? null
                : { left: r.left, right: r.right, top: r.top, height: r.height };
            };
            const strip = head.querySelector(`[data-testid="${id}"]`)!;
            return {
              pills: [...strip.children].map((c) => box(c)!),
              filter: box(head.querySelector("input:not([type=checkbox])"))!,
              line: box(head.querySelector('[data-testid="filter-line"]'))!,
              // Where the title's text is drawn to, not where its box ends.
              title: Math.max(
                ...[
                  ...head.querySelectorAll(
                    '[data-testid="page-title"], [data-testid="page-title"] *',
                  ),
                ].map((el) => el.getBoundingClientRect().right),
              ),
              actions: box(head.querySelector(":scope > .page-actions")),
              headOverflow: head.scrollWidth - head.clientWidth,
              overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
            };
          }, counts);
          console.log(`${route} ${locale} @${width}`, JSON.stringify(m));
          expect(m.pills, "All, four statuses and To review").toHaveLength(6);
          for (const pill of m.pills) {
            expect(Math.abs(pill.top - m.pills[0].top)).toBeLessThan(1);
            expect(Math.abs(pill.height - m.pills[0].height)).toBeLessThan(1);
          }
          const gaps = m.pills.slice(1).map((pill, i) => pill.left - m.pills[i].right);
          expect(gaps[4], "To review stands apart from the statuses").toBeGreaterThan(gaps[3] + 4);
          expect(m.filter.right - m.filter.left, "the filter box is usable").toBeGreaterThan(110);
          expect(m.overflow).toBeLessThanOrEqual(0);
          expect(m.headOverflow).toBeLessThanOrEqual(0);
          expect(m.title, "the title is clear of the line").toBeLessThanOrEqual(m.line.left);
          if (m.actions !== null) expect(m.actions.left).toBeGreaterThanOrEqual(m.line.right);

          // Nothing to review among the drafts: no pill. On beside a status, both hold.
          await page.getByTestId(`${counts}-draft`).click();
          await expect(toReview).toHaveCount(0);
          await page.getByTestId(`${counts}-retired`).click();
          await toReview.click();
          await expect(toReview.getByRole("checkbox")).toBeChecked();
          await expect(page.getByTestId(`${counts}-retired`).getByRole("checkbox")).toBeChecked();
          await expect(toReview).toContainText("32");
          await shot("on");
        });
  });
}
