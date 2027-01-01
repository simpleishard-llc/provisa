// Copyright (c) 2026 SimpleIsHard LLC
// Canary: 25968d90-8bd2-4568-b372-8dcdcfb4cbe3
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2281 (amended 2026-12-09): editing an entity never offers a parameterized table (REQ-1986, a
// parameter column, required or not) or any of its columns. The catalog the edit form's alias table
// pickers read holds one -- a copy of a served table with an optional parameter column added -- and
// at 1280 and 1900 wide the canonical picker lists the served table's columns and none of the
// copy's, with nothing pushing the page wider than the window.

import { test, expect, type Route } from "./coverage";
import { serveRecordsTab } from "./entityRecords";
import { clickHeadAction } from "./source-to-query-helpers";
import { modelColumnName, modelTableLabel } from "../src/naming";

test.describe.configure({ timeout: 180_000 });

const SHOTS = process.env.PROVISA_RENDER_DIR;
const PARAMETERIZED = "get_user_by_name";
// The system domains no alias table picker offers (lib/internalDomains.ts).
const INTERNAL = ["entities", "meta", "ontology", "ops"];

const SCAN = { state: "built", refreshed_at: "2026-12-09 10:00:00", domains: ["crm"], error: null };

const PARTY = {
  name: "party",
  term_id: 7,
  definition: "Someone we deal with",
  normalization: {},
  canonical: [],
  closed: false,
  disclosure: "count",
  survivorship: "most_complete",
  fuzzy_threshold: 0.85,
  text_type: null,
  definition_generated: false,
  name_frequency_threshold: 0.02,
  blocking_keys: null,
  block_size_limit: 1000,
  hub_size_limit: 1000,
  owner: "steward@acme",
  created_at: "2026-12-09T10:00:00Z",
  // Its class term's domains, as GET /admin/entities lists them (entities_router.py): a whole-org
  // term, so the navbar's narrowing of the e2e org's domains never hides it (EntitiesPage.tsx).
  domains: ["*"],
  sources: [],
  hidden_sources: 0,
  scan: SCAN,
};

const DETAIL = {
  ...PARTY,
  can_edit: true,
  attributes: [],
  groundings: [],
  hidden_groundings: 0,
  kinds: [],
  // A typed alias opens the Aliases fold, where the alias table pickers sit.
  aliases: [{ alias: "bob@old.com", canonical: "bob@new.com", negative: false, reason: null }],
  alias_lists: [],
  exclusions: [],
};

type Column = Record<string, unknown> & {
  columnName: string;
  alias: string | null;
  nativeFilterType: string | null;
};
type Table = Record<string, unknown> & {
  id: number;
  domainId: string;
  tableName: string;
  alias: string | null;
  withdrawn?: boolean;
  columns: Column[];
};

for (const width of [1280, 1900]) {
  test(`the entity edit form offers no parameterized table at ${width}px`, async ({
    page,
  }, testInfo) => {
    let served: Table | null = null;
    await page.route("**/admin/graphql", async (route: Route) => {
      const op = (route.request().postDataJSON() as { operationName?: string } | null)
        ?.operationName;
      if (op !== "TableListQuery") return route.continue();
      const response = await route.fetch();
      const body = (await response.json()) as { data: { tables: Table[] } };
      const tables = body.data.tables;
      served =
        tables.find(
          (t) =>
            !t.withdrawn &&
            !INTERNAL.includes(t.domainId) &&
            t.columns.length > 0 &&
            !t.columns.some((c) => c.nativeFilterType),
        ) ?? null;
      expect(served, "the catalog serves a table without parameters").not.toBeNull();
      const copy: Table = {
        ...served!,
        id: Math.max(...tables.map((t) => t.id)) + 1,
        tableName: PARAMETERIZED,
        alias: null,
        columns: [
          ...served!.columns,
          {
            ...served!.columns[0],
            id: -1,
            columnName: "_nf_username",
            nativeFilterType: "path_param",
            nativeFilterRequired: false,
          },
        ],
      };
      return route.fulfill({ response, json: { ...body, data: { tables: [...tables, copy] } } });
    });
    await page.route(
      (url) => url.pathname === "/admin/entities",
      (route) =>
        route.fulfill({ json: { can_create: true, entities: [{ ...PARTY, domains: [] }] } }),
    );
    await page.route(
      (url) => url.pathname === "/admin/entities/party",
      (route) => route.fulfill({ json: DETAIL }),
    );
    await page.route(
      (url) => url.pathname === "/admin/entities/party/golden",
      (route) =>
        route.fulfill({
          json: { views: [], hidden_count: 0, domains: [], request_domains: [], built: true },
        }),
    );
    await page.route(
      (url) => url.pathname === "/admin/entities/party/references",
      (route) => route.fulfill({ json: { references: {}, hidden_count: 0 } }),
    );
    await serveRecordsTab(page, "party");
    await page.setViewportSize({ width, height: 900 });
    await page.goto("/context/entities?entity=party");
    const panel = page.getByTestId("entity-detail-party");
    await expect(panel).toBeVisible({ timeout: 90_000 });
    await panel.getByTestId("entity-tab-matching").click();
    await clickHeadAction(page.getByTestId("entity-edit-party"));
    const canonical = page.getByTestId("entity-edit-alias-list-canonical");
    await canonical.scrollIntoViewIfNeeded();
    await expect
      .poll(() => served, { message: "the catalog was read", timeout: 60_000 })
      .not.toBeNull();
    const table = served!;
    // The picker offers a shared number of options; a search narrows them. The served table's
    // columns are offered; its parameterized copy's, in the same domain, none.
    const listbox = async (search: string) => {
      await canonical.fill(search);
      return page.locator(`#${await canonical.getAttribute("aria-controls")}`);
    };
    // A picker shows a column by the name SQL serves it by.
    const label = modelTableLabel(table);
    const offered = `${label}.${modelColumnName(table.columns[0])}`;
    await expect(
      (await listbox(`${label}.`)).getByRole("option", {
        name: offered,
        exact: true,
      }),
    ).toHaveCount(1);
    const copy = await listbox(`${table.domainId}.${PARAMETERIZED}.`);
    await expect(copy.getByRole("option")).toHaveCount(0);
    if (SHOTS) await page.screenshot({ path: `${SHOTS}/entity-edit-alias-picker-${width}.png` });
    await testInfo.attach(`entity-edit-alias-picker-${width}.png`, {
      body: await page.screenshot({ fullPage: false }),
      contentType: "image/png",
    });
    const overflow = await page.evaluate(
      () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
    );
    expect(overflow, "edit form wider than the window").toBeLessThanOrEqual(0);
  });
}
