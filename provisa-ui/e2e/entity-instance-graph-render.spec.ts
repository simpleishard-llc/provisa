// Copyright (c) 2026 Kenneth Stott
// Canary: 705d3342-5127-4ce8-89a9-9cb9c4196772
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2281 (amended 2026-12-03, ENTITY MAP AND INSTANCE GRAPH): the Entities map's search finds one
// record and draws its own graph, laid out at 1280 and 1900 wide: the record, its neighbours one hop
// out, and the panel of the record picked, with nothing pushing the page wider than the window.

import { test, expect } from "./coverage";

test.describe.configure({ timeout: 180_000 });

const SHOTS = process.env.PROVISA_RENDER_DIR;

const entity = (name: string, term_id: number) => ({
  name,
  term_id,
  hub_table_id: -term_id,
  kind: "resolved",
  definition: `A ${name} we deal with`,
  normalization: {},
  canonical: [],
  closed: false,
  disclosure: "count",
  survivorship: "most_complete",
  fuzzy_threshold: null,
  name_frequency_threshold: null,
  blocking_keys: null,
  block_size_limit: 1000,
  owner: "steward@acme",
  created_at: "2026-12-10T10:00:00Z",
  domains: ["*"],
  sources: [],
  hidden_sources: 0,
  scan: { state: "built", refreshed_at: "2026-12-10 10:00:00", domains: ["crm"], error: null },
});

const SCHEMA = {
  node_labels: ["customer", "company"].map((name, i) => ({
    label: `Entities:${name}`,
    domain_id: "entities",
    table_id: -(7 + i),
    table_label: name,
    properties: ["hub_key", "display_name", "display_source", "first_seen"],
    pk_columns: ["hub_key"],
  })),
  relationship_types: [
    ["WORKS_AT", "customer", "company"],
    ["CHILD_OF", "company", "company"],
  ].map(([type, source, target]) => ({
    type,
    source: `Entities:${source}`,
    target: `Entities:${target}`,
    junction_table_name: "entity_edges",
    properties: ["score", "source_table", "valid_from"],
  })),
};

const neighbour = (key: string, name: string, edges: number) => ({
  neighbour_key: key,
  neighbour_name: name,
  edge_count: edges,
});

/** What the hop, the row and the edge reads answer, by the query they send. */
function answer(query: string): Record<string, unknown>[] {
  if (query.startsWith("MATCH (n:"))
    return [
      {
        hub_key: "company-0001",
        display_name: "Acme Manufacturing Holdings",
        display_source: "crm.accounts.name",
        first_seen: "2026-12-01 09:00:00",
      },
    ];
  if (query.includes("$toKey"))
    return [
      { score: 1, source_table: "contacts", valid_from: "2021-04-01" },
      { score: 0.92, source_table: "orders", valid_from: null },
    ];
  if (query.startsWith("MATCH (b:Entities:customer)-[r:WORKS_AT]"))
    return [
      neighbour("p1", "Beatriz Fernandes", 2),
      neighbour("p2", "Chen Wei", 1),
      neighbour("p3", "Dara O'Connell", 1),
    ];
  if (query.startsWith("MATCH (a:Entities:company)-[r:CHILD_OF]"))
    return [neighbour("c9", "Acme Group", 1)];
  if (query.startsWith("MATCH (b:Entities:company)-[r:CHILD_OF]"))
    return [neighbour("c3", "Acme Logistics", 1), neighbour("c4", "Acme Retail", 1)];
  throw new Error(`no answer for ${query}`);
}

for (const width of [1280, 1900]) {
  test(`one record's graph is found from the map at ${width}px`, async ({ page }, testInfo) => {
    await page.route(
      (url) => url.pathname === "/admin/entities",
      (route) =>
        route.fulfill({
          json: { can_create: false, entities: [entity("customer", 7), entity("company", 8)] },
        }),
    );
    await page.route(
      (url) => url.pathname === "/data/graph-schema",
      // The map reads the model's own labels here too: the two hubs join them.
      async (route) => {
        const response = await route.fetch();
        const served = (await response.json()) as typeof SCHEMA;
        await route.fulfill({
          response,
          json: {
            ...served,
            node_labels: [...served.node_labels, ...SCHEMA.node_labels],
            relationship_types: [...served.relationship_types, ...SCHEMA.relationship_types],
          },
        });
      },
    );
    await page.route(
      (url) => url.pathname === "/admin/entity-graph/rows",
      (route) =>
        route.fulfill({
          json: {
            rows: [{ hub_key: "company-0001", display_name: "Acme Manufacturing Holdings" }],
            more: false,
          },
        }),
    );
    await page.route(
      (url) => url.pathname === "/data/cypher",
      (route) =>
        route.fulfill({
          json: {
            columns: [],
            rows: answer((route.request().postDataJSON() as { query: string }).query),
          },
        }),
    );
    await page.setViewportSize({ width, height: 900 });
    await page.goto("/context/entities?tab=map");
    const shot = async (name: string) => {
      const body = await page.screenshot({
        ...(SHOTS ? { path: `${SHOTS}/${name}-${width}.png` } : {}),
      });
      await testInfo.attach(`${name}-${width}.png`, { body, contentType: "image/png" });
      const overflow = await page.evaluate(
        () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
      );
      expect(overflow, "page wider than the window").toBeLessThanOrEqual(0);
    };
    await expect(page.getByTestId("entity-map")).toBeVisible({ timeout: 90_000 });
    await page.getByTestId("entity-instance-entity").click();
    await page.getByRole("option", { name: "company" }).click();
    await expect(page.getByTestId("entity-instance-record")).toBeVisible();
    await shot("entity-map-search");
    await page.getByTestId("entity-instance-record").fill("acme");
    await page.getByRole("option", { name: "Acme Manufacturing Holdings" }).click();
    const graph = page.getByTestId("entity-instances-graph");
    await expect(graph).toBeVisible();
    await expect(page.getByTestId("entity-instances-reading")).toHaveCount(0);
    await expect(page.getByTestId("entity-instance-row-facts")).toContainText("crm.accounts.name");
    const box = await graph.boundingBox();
    expect(box?.height, "the graph fills the tab").toBeGreaterThan(400);
    await page.waitForTimeout(1500);
    await shot("entity-instance-graph");
    await page.getByTestId("entity-instance-on-map").click();
    await expect(page.getByTestId("entity-map")).toBeVisible();
  });
}
