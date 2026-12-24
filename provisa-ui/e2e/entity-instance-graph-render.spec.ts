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
// REQ-2450: the record found opens its record view, from the map and on the entity panel's Records
// tab: golden record, source records, lineage, related records, and Details closed.

import type { Page, TestInfo } from "@playwright/test";
import { test, expect } from "./coverage";
import { serveRecordsTab } from "./entityRecords";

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

/** The company's panel. */
const DETAIL = {
  ...entity("company", 8),
  can_edit: false,
  attributes: [],
  groundings: [],
  hidden_groundings: 0,
  kinds: [],
  aliases: [],
  alias_lists: [],
  crosswalks: [],
  exclusions: [],
};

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

const place = (domain_id: string, table_id: number, table_name: string, column_name: string) => ({
  domain_id,
  table_id,
  table_name,
  column_name,
  alias: null,
  column_alias: null,
});
const ACCOUNT_NAME = place("crm", 1, "accounts", "name");
const VENDOR_NAME = place("erp", 2, "vendors", "vendor_name");
const HUB_KEY = "8d0f1c1e5b7a4f0c9a63b1de77c2a4f8";
const RECORD = {
  entity: "company",
  hub_key: HUB_KEY,
  display_name: "Acme Manufacturing Holdings",
  details: {
    norm_name: "acme manufacturing holdings",
    first_seen: "2026-12-01 09:00:00",
    last_seen: "2026-12-20 09:00:00",
    retired: false,
    excluded: false,
  },
  golden: {
    values: [
      {
        role: "name",
        label: null,
        column: "display_name",
        value: "Acme Manufacturing Holdings",
        reason: "canonical",
        sources: [ACCOUNT_NAME],
      },
      {
        role: "alias",
        label: null,
        column: "aliases",
        value: "Acme Mfg",
        reason: null,
        sources: [VENDOR_NAME],
      },
      {
        role: "attribute",
        label: "city",
        column: "city",
        value: "Austin",
        reason: "survivorship:most_recent",
        sources: [place("erp", 2, "vendors", "city")],
      },
    ],
    name_withheld: false,
    views: [
      {
        table_id: 9,
        domain_id: "sales",
        table_name: "golden_company",
        made_by: "steward@acme",
        made_at: null,
        refresh_interval: 900,
        columns: ["display_name", "aliases", "city"].map((name) => ({
          name,
          lineage: `sales.golden_company.${name}`,
        })),
      },
    ],
    hidden_count: 0,
    domains: ["finance"],
  },
  sources: [
    {
      ...ACCOUNT_NAME,
      row: "r1",
      source_id: "salesforce",
      key: [{ ...place("crm", 1, "accounts", "id"), value: "1007" }],
      values: [
        {
          ...ACCOUNT_NAME,
          value: "Acme Manufacturing Holdings",
          role: "name",
          key_space: null,
        },
      ],
      evidence: { rung: "key", key_space: "accounts", score: 1, alias: null, reference: null },
    },
    {
      ...VENDOR_NAME,
      row: "r2",
      source_id: "netsuite",
      key: [{ ...place("erp", 2, "vendors", "vendor_no"), value: "V-88" }],
      values: [
        { ...VENDOR_NAME, value: "Acme Mfg", role: "name", key_space: null },
        {
          ...place("erp", 2, "vendors", "city"),
          value: "Austin",
          role: "attribute",
          key_space: null,
        },
      ],
      evidence: {
        rung: "name",
        key_space: null,
        score: 0.9,
        alias: {
          alias: "Acme Mfg",
          canonical: "acme manufacturing holdings",
          stewards: true,
          sources: [],
        },
        reference: null,
      },
    },
  ],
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

interface TermRow {
  id: number;
  name: string;
  entityKind?: string | null;
  retired?: boolean;
  deprecated?: boolean;
}

/** Two of the glossary's own terms read as the terms of the two entities, so the map draws them. */
async function mapped(page: Page) {
  const names = new Map<number, string>();
  await page.route(
    (url) => url.pathname === "/data/graphql",
    async (route) => {
      const response = await route.fetch();
      const body = (await response.json()) as { data?: { _terms?: TermRow[] } };
      const terms = body.data?._terms;
      if (!Array.isArray(terms)) return route.fulfill({ response });
      const live = terms.filter((t) => "entityKind" in t && !t.retired && !t.deprecated);
      if (names.size === 0 && live.length > 1) {
        names.set(live[0].id, "customer");
        names.set(live[1].id, "company");
      }
      const read = terms.map((t) => {
        const name = names.get(t.id);
        if (name === undefined) return t;
        return { ...t, name, ...("entityKind" in t ? { entityKind: "resolved" } : {}) };
      });
      await route.fulfill({ response, json: { ...body, data: { ...body.data, _terms: read } } });
    },
  );
  await page.route(
    (url) => url.pathname === "/admin/entity-graph/stating",
    (route) =>
      route.fulfill({
        json: {
          hidden_count: 0,
          relationships: [
            {
              edge_type: "WORKS_AT",
              from_entity: "customer",
              to_entity: "company",
              hierarchical: false,
            },
          ],
        },
      }),
  );
}

/** What the page reads of the two entities, their records and the reader's graph. */
async function served(page: Page) {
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
  await serveRecordsTab(page, "company", [
    { hub_key: HUB_KEY, display_name: "Acme Manufacturing Holdings" },
  ]);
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
  await page.route(
    (url) => url.pathname === "/admin/entities/company",
    (route) =>
      route.fulfill({
        json: DETAIL,
      }),
  );
  await page.route(
    (url) => url.pathname === "/admin/entities/company/golden",
    (route) => route.fulfill({ json: { views: [], hidden_count: 0, domains: ["finance"] } }),
  );
  await page.route(
    (url) => url.pathname === "/admin/entities/company/record",
    (route) => route.fulfill({ json: RECORD }),
  );
}

/** Takes a picture of the window, which nothing on the page may be wider than. */
const shooter = (page: Page, testInfo: TestInfo, width: number) => async (name: string) => {
  const body = await page.screenshot({
    ...(SHOTS ? { path: `${SHOTS}/${name}-${width}.png` } : {}),
  });
  await testInfo.attach(`${name}-${width}.png`, { body, contentType: "image/png" });
  const overflow = await page.evaluate(
    () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
  );
  expect(overflow, "page wider than the window").toBeLessThanOrEqual(0);
};

/** Each part of the record view open, scrolled to and pictured. */
async function readsTopDown(page: Page, shot: (name: string) => Promise<void>, where: string) {
  await expect(page.getByTestId("entity-record-golden-city")).toContainText("Austin");
  await expect(page.getByTestId("entity-record-source-r2")).toContainText("Acme Mfg");
  await expect(page.getByTestId("entity-record-details")).toHaveCount(0);
  await expect(page.getByTestId("entity-instances-graph")).toBeVisible();
  await expect(page.getByTestId("entity-instances-reading")).toHaveCount(0);
  await page.waitForTimeout(1500);
  // In the narrow panel the picked record goes under the graph, not beside it.
  const graph = await page.getByTestId("entity-instances-graph").boundingBox();
  expect(graph?.width, "the related graph has room to read").toBeGreaterThan(400);
  const parts = ["golden", "sources", "lineage", "related"];
  const tops: number[] = [];
  for (const part of parts)
    tops.push((await page.getByTestId(`entity-record-${part}`).boundingBox())!.y);
  expect(tops, "the parts run top down").toEqual([...tops].sort((a, b) => a - b));
  for (const part of parts) {
    await page
      .getByTestId(`entity-record-${part}`)
      .evaluate((section) => section.scrollIntoView({ block: "start" }));
    await shot(`entity-record-${where}-${part}`);
  }
}

for (const width of [1280, 1900]) {
  test(`one record is found on the Records tab at ${width}px`, async ({ page }, testInfo) => {
    await served(page);
    await page.setViewportSize({ width, height: 900 });
    await page.goto("/context/entities?entity=company");
    const shot = shooter(page, testInfo, width);
    await expect(page.getByTestId("entity-records-counts")).toBeVisible({ timeout: 90_000 });
    await shot("entity-records-tab");
    await page.getByTestId("entity-records-find").fill("acme");
    await page.getByRole("option", { name: "Acme Manufacturing Holdings" }).click();
    await expect(page).toHaveURL(new RegExp(`record=${HUB_KEY}`));
    await readsTopDown(page, shot, "panel");
    await page.goBack();
    await expect(page.getByTestId("entity-records-counts")).toBeVisible();
  });

  test(`one record's graph is found from the map at ${width}px`, async ({ page }, testInfo) => {
    await served(page);
    await mapped(page);
    await page.setViewportSize({ width, height: 900 });
    await page.goto("/context/entities?tab=map");
    const shot = shooter(page, testInfo, width);
    await expect(page.getByTestId("entity-map")).toBeVisible({ timeout: 90_000 });
    await page.getByTestId("entity-instance-entity").click();
    await page.getByRole("option", { name: "company" }).click();
    await expect(page.getByTestId("entity-instance-record")).toBeVisible();
    // The map opens on the entity chosen, and its detail beside it searches for a record too.
    const find = page.getByTestId("entity-map-side-panel").getByTestId("entity-map-record");
    await expect(find).toBeVisible();
    await page.waitForTimeout(1500);
    await shot("entity-map-search");
    await find.fill("acme");
    await page.getByRole("option", { name: "Acme Manufacturing Holdings" }).click();
    const graph = page.getByTestId("entity-instances-graph");
    await expect(graph).toBeVisible();
    await readsTopDown(page, shot, "map");
    const box = await graph.boundingBox();
    expect(box?.height, "the graph has room to read").toBeGreaterThan(400);
    await page.getByTestId("entity-instance-on-map").click();
    await expect(page.getByTestId("entity-map")).toBeVisible();
    await expect(find).toBeVisible();
  });
}
