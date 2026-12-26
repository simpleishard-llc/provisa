// Copyright (c) 2026 Kenneth Stott
// Canary: 91d4e07b-2f6c-4a83-b5e9-7c08f3a6d21e
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2252 (amended 2026-11-22): a table's links appear as soon as it is registered, without a
// reload. The Ontology page reads what the role is served; golden records of the shipped config's
// pet are adopted there, and the new table's panel links it on every surface. Nothing is answered
// for the server, and the page is loaded once: a reload would read everything again and hide a
// list or a link kept from before.

import { test, expect, BACKEND_URL } from "./coverage";

const DOMAIN = "pet-store";
const NAME = `golden_pet_${Date.now().toString(36)}`;
const SURFACES = ["cypher", "sql", "graphql", "rest", "grpc", "jsonapi", "mcp"];

async function gql(query: string, variables: Record<string, unknown> = {}) {
  const res = await fetch(`${BACKEND_URL}/admin/graphql`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ query, variables }),
  });
  const body = (await res.json()) as { data?: Record<string, unknown>; errors?: unknown[] };
  if (!res.ok || body.errors) throw new Error(`${res.status} ${JSON.stringify(body)}`);
  return body.data as Record<string, unknown>;
}

test.describe("golden records adopted on the Ontology page", () => {
  test.describe.configure({ timeout: 240_000 });

  test.beforeAll(async () => {
    // Its records are offered for adoption once its first refresh has built them.
    const res = await fetch(`${BACKEND_URL}/admin/entities/pet/refresh`, { method: "POST" });
    if (!res.ok) throw new Error(`Refreshing pet failed: ${res.status} ${await res.text()}`);
  });

  test.afterAll(async () => {
    const { tables } = (await gql(`{ tables { id tableName } }`)) as {
      tables: { id: number; tableName: string }[];
    };
    for (const { id } of tables.filter((t) => t.tableName === NAME))
      await gql(`mutation D($id: Int!) { deleteTable(id: $id) { success message } }`, { id });
  });

  test("the adopted table has every query link at once", async ({ page }) => {
    let loads = 0;
    page.on("load", () => (loads += 1));
    await page.goto("/context/ontology");
    await expect(page.getByTestId("glossary-search")).toBeVisible({ timeout: 90_000 });
    await page.getByTestId("glossary-search").fill("pet");
    await page
      .locator("[data-testid^='glossary-item-']")
      .filter({ has: page.getByText("pet", { exact: true }) })
      .first()
      .click();
    await page.getByTestId("term-detail-tab-entity").click();
    await expect(page.getByTestId("entity-detail-pet")).toBeVisible({ timeout: 60_000 });

    await page.getByTestId("entity-golden-adopt").click();
    const name = page.getByTestId("golden-name");
    await expect(name).toHaveValue("golden_pet");
    await name.fill(NAME);
    const domain = page.getByTestId("golden-domain");
    if ((await domain.inputValue()) === "") {
      await domain.click();
      await page.getByRole("option", { name: DOMAIN, exact: true }).click();
    }
    await page.getByTestId("golden-save").click();

    // The table's own link, named domain.table; its relationships' links also name the table.
    const adopted = page
      .getByTestId("entity-golden")
      .getByRole("link", { name: `${DOMAIN}.${NAME}`, exact: true });
    await expect(adopted).toBeVisible({ timeout: 90_000 });
    await adopted.click();
    await expect(page.getByTestId("table-identity-query-links")).toBeVisible({ timeout: 60_000 });
    for (const surface of SURFACES)
      await expect(page.getByTestId(`table-identity-query-${surface}`)).toBeAttached({
        timeout: 30_000,
      });
    // The links the row has no room for are in the (...) menu at its end.
    const more = page.getByTestId("table-identity-query-more");
    if (await more.isVisible()) await more.click();
    for (const surface of SURFACES)
      await expect(
        page.getByTestId(`table-identity-query-${surface}`).filter({ visible: true }),
      ).toBeVisible();
    expect(loads, "the page was loaded once").toBe(1);
  });
});
