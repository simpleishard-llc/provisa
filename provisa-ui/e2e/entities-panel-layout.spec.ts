// Copyright (c) 2026 SimpleIsHard LLC
// Canary: 01ebf155-dd6d-4891-8d48-79293fec7c07
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2281, REQ-2277 rule 7: the Entities page's detail panel lays its body out with the standard
// rhythm (PanelBody and its sections: scan, references, aliases, exclusions) at 1280 and 1900
// wide, with nothing pushing the page wider than the window. The entities are the route's answer,
// so the panel shows every section whatever the backend holds.

import { test, expect } from "./coverage";

test.describe.configure({ timeout: 180_000 });

const SCAN = { state: "built", refreshed_at: "2026-11-30 10:00:00", domains: ["crm"], error: null };

const PARTY = {
  name: "party",
  term_id: 7,
  definition: "Someone we deal with",
  rules: ["trim", "lowercase"],
  disclosure: "count",
  survivorship: "preferred_source",
  fuzzy_threshold: 0.85,
  owner: "steward@acme",
  created_at: "2026-11-30T10:00:00Z",
  sources: [
    { domain_id: "crm", table_id: 1, table_name: "customers", column_name: "email" },
    { domain_id: "sales", table_id: 2, table_name: "orders", column_name: "buyer_email" },
  ],
  hidden_sources: 1,
  scan: SCAN,
};

const DETAIL = {
  ...PARTY,
  can_edit: true,
  aliases: [
    { alias: "noreply@x.com", canonical: null, negative: true, reason: "system" },
    { alias: "bob@old.com", canonical: "bob@new.com", negative: false, reason: null },
  ],
  exclusions: [
    {
      id: 3,
      hub_key: "k1",
      reason: "another Bob",
      excluded_by: "steward@acme",
      reversed: false,
      reversal_reason: null,
      domain_id: null,
      hidden: false,
    },
  ],
};

for (const width of [1280, 1900]) {
  test(`the Entities detail panel keeps the standard body at ${width}px`, async ({
    page,
  }, testInfo) => {
    await page.route(
      (url) => url.pathname === "/admin/entities",
      (route) => route.fulfill({ json: { can_create: true, entities: [PARTY] } }),
    );
    await page.route(
      (url) => url.pathname === "/admin/entities/party",
      (route) => route.fulfill({ json: DETAIL }),
    );
    await page.setViewportSize({ width, height: 900 });
    await page.goto("/context/entities?entity=party");
    const panel = page.getByTestId("entity-detail-party");
    await expect(panel).toBeVisible({ timeout: 90_000 });
    await expect(panel).toHaveClass(/panel-body/);
    await expect(panel.locator(".panel-section")).toHaveCount(4);
    await expect(page.getByTestId("entity-references-crm")).toBeVisible();
    await expect(page.getByTestId("entity-alias-form")).toBeVisible();
    await testInfo.attach(`entities-panel-${width}.png`, {
      body: await page.screenshot({ fullPage: false }),
      contentType: "image/png",
    });
    const overflow = await page.evaluate(
      () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
    );
    expect(overflow, "page wider than the window").toBeLessThanOrEqual(0);
  });
}
