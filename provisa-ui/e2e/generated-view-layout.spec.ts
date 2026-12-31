// Copyright (c) 2026 SimpleIsHard LLC
// Canary: d4322861-b7a3-412c-9cf2-3c3cdebe275b
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2281, A GENERATED VIEW'S SQL IS NOT EDITED: an adopted view's Query section names the entity
// its SQL is generated from, linked to it, and offers no editing of the SQL; it lays out at 1280 and
// 1900 wide, with nothing pushing the page wider.

import type { Route } from "@playwright/test";
import { test, expect } from "./coverage";
import { openListRowDetail } from "./source-to-query-helpers";

test.describe.configure({ timeout: 180_000 });

const SQL =
  'SELECT h.hub_key, h.display_name, v.aliases, v.sources, v."email" FROM "entities"."party" AS h ' +
  'LEFT JOIN "entities"."party__values" AS v ON v.hub_key = h.hub_key';

/** The demo's pets table, answered as a view a domain adopted an entity's golden records as. */
function adopted(value: unknown): unknown {
  if (Array.isArray(value)) return value.map(adopted);
  if (value === null || typeof value !== "object") return value;
  const row = Object.fromEntries(Object.entries(value).map(([k, v]) => [k, adopted(v)]));
  if (row.tableName !== "pets" || !("viewSql" in row)) return row;
  return {
    ...row,
    sourceId: "__derived__",
    viewSql: SQL,
    materialize: true,
    generatedFrom: { __typename: "ViewGeneratorType", kind: "entity", entity: "party" },
  };
}

for (const width of [1280, 1900]) {
  test(`an adopted view names its entity and is not edited, at ${width}px`, async ({
    page,
  }, testInfo) => {
    await page.addInitScript(() => localStorage.setItem("provisa_tour_seen", "true"));
    await page.route("**/admin/graphql", async (route: Route) => {
      const answer = await route.fetch();
      await route.fulfill({ response: answer, json: adopted(await answer.json()) });
    });
    await page.setViewportSize({ width, height: 1100 });
    await page.goto("/views");
    const row = page.locator("tr").filter({ hasText: "pets" }).first();
    await row.waitFor({ timeout: 90_000 });
    await openListRowDetail(row);
    await page.getByTestId("table-section-query").click();

    const from = page.getByTestId("table-read-generated-from");
    await expect(from).toContainText("party");
    await expect(from.getByRole("link")).toHaveAttribute("href", /entity=party/);
    await expect(page.getByTestId("table-read-view-edit-definition")).toHaveCount(0);
    await expect(page.getByTestId("table-read-view-edit-sql")).toHaveText("Open in Explorer");
    await testInfo.attach(`generated-view-${width}.png`, {
      body: await page.screenshot({ fullPage: true }),
      contentType: "image/png",
    });
    const overflow = await page.evaluate(
      () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
    );
    expect(overflow, "page wider than the window").toBeLessThanOrEqual(0);
    // A read the page still has under way is answered before the test is over.
    await page.unrouteAll({ behavior: "wait" });
  });
}
