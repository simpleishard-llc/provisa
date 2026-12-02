// Copyright (c) 2026 Kenneth Stott
// Canary: 5f81b2d6-0c47-4e93-a8d5-e2b96c1f0a37
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2281 (amended 2026-12-01): the Entities page's Relationship types tab -- the closed list of
// edge types, with its add form open -- lays out at 1280 and 1900 wide with nothing pushing the
// page wider than the window, and declares no edges. The list is the route's answer.

import { test, expect } from "./coverage";

test.describe.configure({ timeout: 180_000 });

const SCAN = {
  state: "built",
  refreshed_at: "2026-11-30 10:00:00",
  domains: ["gleif"],
  error: null,
};

const TYPES = {
  can_create: true,
  scan: SCAN,
  types: [
    {
      name: "parent_of",
      from_entity: "lei",
      to_entity: "lei",
      inverse_name: "child_of",
      hierarchical: true,
      transitive: true,
      description: null,
      cypher_type: "PARENT_OF",
    },
    {
      name: "employs",
      from_entity: "company",
      to_entity: "person",
      inverse_name: "employed_by",
      hierarchical: false,
      transitive: false,
      description: null,
      cypher_type: "EMPLOYS",
    },
  ],
};

for (const width of [1280, 1900]) {
  test(`the Relationship types tab lays out at ${width}px`, async ({ page }, testInfo) => {
    await page.route(
      (url) => url.pathname === "/admin/entities",
      (route) => route.fulfill({ json: { can_create: true, entities: [] } }),
    );
    await page.route(
      (url) => url.pathname === "/admin/entity-graph/types",
      (route) => route.fulfill({ json: TYPES }),
    );
    await page.setViewportSize({ width, height: 1100 });
    await page.goto("/context/entities?tab=types");
    await expect(page.getByTestId("entity-graph-type-parent_of")).toBeVisible({
      timeout: 90_000,
    });
    await page.getByTestId("entity-graph-type-add").click();
    await expect(page.getByTestId("entity-graph-type-form")).toBeVisible();
    await expect(page.getByTestId("entity-graph-declarations")).toHaveCount(0);
    await testInfo.attach(`entity-graph-${width}.png`, {
      body: await page.screenshot({ fullPage: true }),
      contentType: "image/png",
    });
    const overflow = await page.evaluate(
      () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
    );
    expect(overflow, "page wider than the window").toBeLessThanOrEqual(0);
  });
}
