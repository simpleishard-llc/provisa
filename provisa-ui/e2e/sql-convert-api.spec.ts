// Copyright (c) 2026 Kenneth Stott
// Canary: 3c5b8e1d-7a42-4f09-9d61-2e8b0c4a7f15
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2377: the SQL explorer's Convert to API icon converts the editor's statement on the server
// and shows each surface's equivalent, at 1280 and 1900 wide, with a link that opens it in that
// explorer; a surface with none names the clause.

import { test, expect, BACKEND_URL } from "./coverage";
import { typeSql } from "./source-to-query-helpers";

const ADMIN_GQL = `${BACKEND_URL}/admin/graphql`;

const SQL =
  "select species, count(*) from pet_store.pets group by species order by species limit 10";

for (const width of [1280, 1900]) {
  test(`Convert to API shows each equivalent at ${width}px`, async ({ page }, testInfo) => {
    await page.setViewportSize({ width, height: 900 });
    await page.goto("/sql");
    await page.waitForSelector(".cm-content", { timeout: 30000 });
    await typeSql(page, SQL);

    const converted = page.waitForResponse(
      (r) => r.url().endsWith("/data/sql/convert") && r.request().method() === "POST",
    );
    await page.getByTestId("sql-convert-api").click();
    expect((await converted).ok()).toBeTruthy();

    const modal = page.getByTestId("sql-convert-modal");
    await expect(page.getByTestId("sql-convert-query-graphql")).toContainText(
      "GroupBy(by: [species]",
    );
    await testInfo.attach(`sql-convert-graphql-${width}.png`, {
      body: await page.screenshot({
        path: testInfo.outputPath(`sql-convert-graphql-${width}.png`),
      }),
      contentType: "image/png",
    });
    // The answer fits the window: no tab or query runs past its edge.
    const box = await modal.locator(".mantine-Modal-content").boundingBox();
    expect(box).not.toBeNull();
    expect(box!.x).toBeGreaterThanOrEqual(0);
    expect(box!.x + box!.width).toBeLessThanOrEqual(width);

    // HAVING-free, ordered by its key: JSON:API reads it as one page per group.
    await page.getByTestId("sql-convert-tab-jsonapi").click();
    await expect(page.getByTestId("sql-convert-query-jsonapi")).toContainText("groupBy=species");
    await testInfo.attach(`sql-convert-jsonapi-${width}.png`, {
      body: await page.screenshot({
        path: testInfo.outputPath(`sql-convert-jsonapi-${width}.png`),
      }),
      contentType: "image/png",
    });

    await page.getByTestId("sql-convert-tab-graphql").click();
    await page.getByTestId("sql-convert-open-graphql").click();
    await expect(page).toHaveURL(/\/query$/);
  });
}

test("Convert to API names the clause a surface has no equivalent for", async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 900 });
  await page.goto("/sql");
  await page.waitForSelector(".cm-content", { timeout: 30000 });
  await typeSql(page, "select distinct species from pet_store.pets");
  await page.getByTestId("sql-convert-api").click();
  const none = page.getByTestId("sql-convert-none-graphql");
  await expect(none).toContainText("DISTINCT");
});

test("Convert to API gives JSON:API's first page of a statement with no LIMIT", async ({
  page,
}) => {
  await page.setViewportSize({ width: 1280, height: 900 });
  await page.goto("/sql");
  await page.waitForSelector(".cm-content", { timeout: 30000 });
  await typeSql(page, "select name, species from pet_store.pets");
  await page.getByTestId("sql-convert-api").click();
  await page.getByTestId("sql-convert-tab-jsonapi").click();
  await expect(page.getByTestId("sql-convert-query-jsonapi")).toContainText("page[size]=1000");
  await expect(page.getByTestId("sql-convert-first-page-jsonapi")).toContainText("links.next");
  await page.getByTestId("sql-convert-open-jsonapi").click();
  await expect(page).toHaveURL(/\/jsonapi$/);
});

test("Convert to API creates the relationship a join lacks, then converts it", async ({
  page,
  request,
}) => {
  const id = `convert-e2e-${Date.now().toString(36)}`;
  await page.setViewportSize({ width: 1280, height: 900 });
  await page.goto("/sql");
  await page.waitForSelector(".cm-content", { timeout: 30000 });
  await typeSql(
    page,
    "select p.name, e.first_name as employee from pet_store.pets p join shelter.employees e on e.first_name = p.name",
  );
  await page.getByTestId("sql-convert-api").click();
  await page.getByTestId("sql-convert-create-graphql").click();
  await expect(page.getByTestId("rel-form-source-table")).toHaveValue("pets");
  await expect(page.getByTestId("rel-form-target-table")).toHaveValue("employees");
  // No key settles how many rows meet, so it is picked.
  await expect(page.getByTestId("rel-form-save")).toBeDisabled();
  await page.getByTestId("rel-form-id").fill(id);
  await page.getByTestId("rel-form-cardinality").click();
  await page.getByRole("option", { name: /one-to-many/i }).click();
  try {
    await page.getByTestId("rel-form-save").click();
    await expect(page.getByTestId("sql-convert-query-graphql")).toContainText(
      /employee: first_?name/i,
      {
        timeout: 60000,
      },
    );
  } finally {
    await request.post(ADMIN_GQL, {
      data: { query: `mutation { deleteRelationship(id: "${id}") { success } }` },
    });
  }
});
