// Copyright (c) 2026 Kenneth Stott
// Canary: 5f81b2d6-0c47-4e93-a8d5-e2b96c1f0a37
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2281 (amended 2026-11-30): the Entities page's entity graph -- the relationship types and
// the edge declarations, each with its add form open -- lays out at 1280 and 1900 wide with
// nothing pushing the page wider than the window. The lists are the routes' answers.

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

const DECLARATIONS = {
  hidden_count: 1,
  tables: [
    {
      id: 21,
      domain_id: "gleif",
      table_name: "level2",
      columns: [
        { name: "child", data_type: "varchar" },
        { name: "kind", data_type: "varchar" },
        { name: "parent", data_type: "varchar" },
      ],
    },
  ],
  declarations: [
    {
      id: 4,
      table_id: 21,
      table_name: "level2",
      domain_id: "gleif",
      from_column: "parent",
      to_column: "child",
      edge_type: null,
      kind_column: "kind",
      kind_map: {
        IS_DIRECTLY_CONSOLIDATED_BY: "parent_of",
        IS_ULTIMATELY_CONSOLIDATED_BY: "parent_of",
      },
      valid_from_column: null,
      valid_to_column: null,
      declared_by: "steward@acme",
      can_withdraw: true,
    },
  ],
};

for (const width of [1280, 1900]) {
  test(`the entity graph lays out at ${width}px`, async ({ page }, testInfo) => {
    await page.route(
      (url) => url.pathname === "/admin/entities",
      (route) => route.fulfill({ json: { can_create: true, entities: [] } }),
    );
    await page.route(
      (url) => url.pathname === "/admin/entity-graph/types",
      (route) => route.fulfill({ json: TYPES }),
    );
    await page.route(
      (url) => url.pathname === "/admin/entity-graph/declarations",
      (route) => route.fulfill({ json: DECLARATIONS }),
    );
    await page.setViewportSize({ width, height: 1100 });
    await page.goto("/context/entities");
    await expect(page.getByTestId("entity-graph-type-parent_of")).toBeVisible({
      timeout: 90_000,
    });
    await expect(page.getByTestId("entity-graph-declaration-4")).toBeVisible();
    await page.getByTestId("entity-graph-type-add").click();
    await expect(page.getByTestId("entity-graph-type-form")).toBeVisible();
    await page.getByTestId("entity-graph-type-add").click();
    await page.getByTestId("entity-graph-declaration-add").click();
    await expect(page.getByTestId("entity-graph-declaration-form")).toBeVisible();
    await page.getByTestId("entity-graph-declarations").scrollIntoViewIfNeeded();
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
