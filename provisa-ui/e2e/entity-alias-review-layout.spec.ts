// Copyright (c) 2026 SimpleIsHard LLC
// Canary: a27d9f04-5b61-4e38-9c8e-6f3b1d07e952
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2281 rule 12: the Entities page's Alias review tab (the suggested aliases by score, and the
// accept and decline bar once a row is selected) lays out at 1280 and 1900 wide, with nothing
// pushing the page wider than the window.

import { test, expect } from "./coverage";

test.describe.configure({ timeout: 180_000 });

const REVIEW = {
  can_decide: true,
  suggestions: [
    {
      entity: "company",
      alias: "International Business Machines Corp",
      score: 0.84,
      options: [
        { canonical: "International Business Machines", score: 0.84, signals: { match: 0.84 } },
        { canonical: "International Business Machine Tools", score: 0.5, signals: { match: 0.5 } },
      ],
      seen: [
        { kind: "fuzzy", domain_id: "crm", table_name: "customers", column_name: "company_name" },
      ],
    },
    {
      entity: "company",
      alias: "Big Blue",
      score: 0.6667,
      options: [
        { canonical: "ibm", score: 0.6667, signals: { agreement: 0.6667 } },
        { canonical: "ibm uk", score: 0.3333, signals: { agreement: 0.3333 } },
      ],
      seen: [{ kind: "column", domain_id: "crm", table_name: "firms", column_name: "aka" }],
    },
    {
      entity: "company",
      alias: "Acmee",
      score: 0.7,
      options: [{ canonical: "Acme", score: 0.7, signals: { similarity: 0.8, confidence: 0.61 } }],
      seen: [{ kind: "mention", domain_id: null, table_name: null, column_name: null }],
    },
  ],
  hidden_count: 2,
};

for (const width of [1280, 1900]) {
  test(`the Alias review tab lays out at ${width}px`, async ({ page }, testInfo) => {
    await page.route(
      (url) => url.pathname === "/admin/entity-alias-review",
      (route) => route.fulfill({ json: REVIEW }),
    );
    await page.setViewportSize({ width, height: 1100 });
    await page.goto("/context/entities?tab=aliases");
    const first = page.getByTestId("entity-alias-review-item-0");
    await expect(first).toBeVisible({ timeout: 90_000 });
    await first.getByRole("checkbox").check();
    await expect(page.getByTestId("entity-alias-review-bulk")).toBeVisible();
    await testInfo.attach(`entity-alias-review-${width}.png`, {
      body: await page.screenshot({ fullPage: true }),
      contentType: "image/png",
    });
    const overflow = await page.evaluate(
      () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
    );
    expect(overflow, "page wider than the window").toBeLessThanOrEqual(0);
  });
}
