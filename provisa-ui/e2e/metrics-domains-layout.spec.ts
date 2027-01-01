// Copyright (c) 2026 SimpleIsHard LLC
// Canary: 9351bc1e-d37f-4ab3-bd87-2b421c240fd1
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1319 (amended 2026-12-04): the Metrics page takes the navbar's Domains filter, and a metric's
// detail states its domains, derived from the tables it reads; the page lays out at 1280 and 1900
// wide, with nothing pushing it wider than the window. REQ-2342: the detail names its owners.

import type { Route } from "@playwright/test";
import { test, expect } from "./coverage";
import { clickHeadAction } from "./source-to-query-helpers";

test.describe.configure({ timeout: 180_000 });

const METRIC = {
  __typename: "MetricType",
  name: "collected_across_domains",
  expression: "SUM(orders.amount) - SUM(invoices.amount)",
  datatype: "numeric",
  description: "Booked revenue net of invoiced amounts",
  aiContext: null,
  visibleTo: null,
  fromFact: null,
  term: null,
  dimensions: ["customers.region"],
  domains: ["finance", "sales"],
  owners: ["ana"],
  public: true,
  termId: null,
  factTableId: null,
  listedDomains: ["finance", "sales"],
  expressionParts: [
    {
      __typename: "MetricExpressionPartType",
      text: "SUM(orders.amount) - SUM(invoices.amount)",
      tableId: null,
      column: null,
    },
  ],
  dimensionColumns: [
    {
      __typename: "MetricDimensionType",
      name: "customers.region",
      tableId: 1,
      table: "customers",
      column: "region",
      path: [],
    },
  ],
  dependentViews: [],
};

for (const width of [1280, 1900]) {
  test(`the Metrics page lays out at ${width}px`, async ({ page }, testInfo) => {
    await page.route("**/admin/graphql", async (route: Route) => {
      const op = (route.request().postDataJSON() as { operationName?: string } | null)
        ?.operationName;
      if (op === "MetricsQuery") return route.fulfill({ json: { data: { metrics: [METRIC] } } });
      return route.continue();
    });
    await page.setViewportSize({ width, height: 1100 });
    await page.goto(`/metrics?metric=${METRIC.name}`);
    await expect(page.getByTestId("navbar-domain-trigger")).toBeVisible({ timeout: 90_000 });
    await expect(page.getByTestId(`metric-domains-${METRIC.name}`)).toHaveText("finance, sales", {
      timeout: 90_000,
    });
    // REQ-2342: and the people its Owner field names.
    await expect(page.getByTestId(`metric-owners-${METRIC.name}`)).toHaveText("ana");
    // REQ-2319: and that it is listed in every domain.
    await expect(page.getByTestId(`metric-public-${METRIC.name}`)).toHaveText("Yes");
    await testInfo.attach(`metrics-domains-${width}.png`, {
      body: await page.screenshot({ fullPage: true }),
      contentType: "image/png",
    });
    const overflow = await page.evaluate(
      () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
    );
    expect(overflow, "page wider than the window").toBeLessThanOrEqual(0);
    // Beside the open panel the list keeps its Description column inside its own width.
    await expect(page.getByTestId("metrics-sort-description")).toBeInViewport();
    await expect
      .poll(
        () =>
          page
            .getByTestId("metrics-table")
            .evaluate(
              (table) => table.parentElement!.scrollWidth - table.parentElement!.clientWidth,
            ),
        { message: "list wider than its room" },
      )
      .toBeLessThanOrEqual(0);
  });
}

// REQ-2342: the edit form carries the Owner field, holding the people the metric names. A metric
// reading no table is in no domain, so every user reaches it and its Edit is offered.
const OWNED = { ...METRIC, name: "owned_by_ana", domains: [] as string[] };

for (const width of [1280, 1900]) {
  test(`the metric form's Owner field lays out at ${width}px`, async ({ page }, testInfo) => {
    await page.route("**/admin/graphql", async (route: Route) => {
      const op = (route.request().postDataJSON() as { operationName?: string } | null)
        ?.operationName;
      if (op === "MetricsQuery") return route.fulfill({ json: { data: { metrics: [OWNED] } } });
      return route.continue();
    });
    await page.setViewportSize({ width, height: 1100 });
    await page.goto(`/metrics?metric=${OWNED.name}`);
    await expect(page.getByTestId(`metric-owners-${OWNED.name}`)).toHaveText("ana", {
      timeout: 90_000,
    });
    await clickHeadAction(page.getByTestId(`metric-detail-edit-${OWNED.name}`));
    const owner = page.getByTestId("metric-owner-input");
    await owner.scrollIntoViewIfNeeded();
    await expect(owner).toBeVisible();
    // REQ-2319: and the Public switch.
    await expect(page.getByTestId("metric-public-input")).toBeChecked();
    await testInfo.attach(`metrics-owner-form-${width}.png`, {
      body: await page.screenshot({ fullPage: true }),
      contentType: "image/png",
    });
    const overflow = await page.evaluate(
      () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
    );
    expect(overflow, "page wider than the window").toBeLessThanOrEqual(0);
  });
}
