// Copyright (c) 2026 Kenneth Stott
// Canary: 02d35090-f1f3-49d4-9c44-39c17f13c7aa
// Canary: placeholder
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.

import { test, expect, BACKEND_URL } from "./coverage";
import { retireSourceTables, testSourceId } from "./retire-source-tables";
import { isAssignableDomain } from "../src/lib/internalDomains";
import {
  addSourceOfType,
  listedTableNames,
  openRegisterForm,
  submitSourceAndExpectListed,
  waitForSourceServing,
} from "./source-to-query-helpers";

// This attempt's own source, its stamp and schema, set in beforeEach (REQ-2248: the source is
// kept after the test, with its table retired, and a retired table keeps its name and key, so a
// retry or a later run registers under names no earlier attempt holds).
let SOURCE_ID = "";
let STAMP = "";
let SCHEMA_NAME = ""; // pgwire_replica.schema_name()'s convention: the sql-normalized source id
const GQL = `${BACKEND_URL}/admin/graphql`;
const GLOB = "demo/files/northwind/**";

// LINQ4J maps camelCase CSV headers to snake_case column names
// visibleTo must be non-empty — empty list means "visible to no role" in Provisa's governance model
const CUSTOMERS_COLUMNS = [
  { name: "customer_id", visibleTo: ["developer", "org_admin", "analyst"] },
  { name: "company_name", visibleTo: ["developer", "org_admin", "analyst"] },
  { name: "contact_name", visibleTo: ["developer", "org_admin", "analyst"] },
  { name: "contact_title", visibleTo: ["developer", "org_admin", "analyst"] },
  { name: "address", visibleTo: ["developer", "org_admin", "analyst"] },
  { name: "city", visibleTo: ["developer", "org_admin", "analyst"] },
  { name: "region", visibleTo: ["developer", "org_admin", "analyst"] },
  { name: "postal_code", visibleTo: ["developer", "org_admin", "analyst"] },
  { name: "country", visibleTo: ["developer", "org_admin", "analyst"] },
  { name: "phone", visibleTo: ["developer", "org_admin", "analyst"] },
  { name: "fax", visibleTo: ["developer", "org_admin", "analyst"] },
];

async function gql(query: string, variables: Record<string, unknown> = {}) {
  const res = await fetch(GQL, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ query, variables }),
  });
  return res.json();
}

async function getDomainId(): Promise<string> {
  const res = await gql(`{ domains { id } }`);
  const domains: Array<{ id: string }> = res.data?.domains ?? [];
  // The first domain a table may be put into: the form offers no internal one (meta, ontology, ops).
  const d = domains.find((d) => isAssignableDomain(d.id));
  if (!d) {
    throw new Error(
      `no assignable domain among ${JSON.stringify(domains)}: ${JSON.stringify(res)}`,
    );
  }
  return d.id;
}

test.beforeEach(() => {
  SOURCE_ID = testSourceId("northwind");
  STAMP = SOURCE_ID.split("_").pop()!;
  SCHEMA_NAME = SOURCE_ID.replace(/-/g, "_");
});

// The test retires the table it registered and leaves its source (REQ-2248).
test.afterEach(async () => {
  await retireSourceTables(gql, SOURCE_ID);
});

test("file connector: add northwind source and query customers", async ({ page }) => {
  test.setTimeout(300000); // cold pgwire-file JVM start, as file-connector-multi-format allows

  // ── 1. Add Files source via UI ────────────────────────────────────────────
  await page.goto("/sources");
  // /sources sits behind a CapabilityGate, so the header does not render until the identity
  // bootstrap resolves — app boot, /setup/status, /auth/me and the roles query, on a runner with
  // five other workers competing. 15 s covered the render but not the bootstrap in front of it.
  await page.waitForSelector(".page-header", { timeout: 60000 });

  await addSourceOfType(page, "files");

  await page.getByTestId("sources-id-input").fill(SOURCE_ID);
  await page.getByTestId("sources-type-select").selectOption("files");
  await page.waitForSelector('[data-testid="files-path-input"]', { timeout: 5000 });

  await page.getByTestId("files-path-input").fill(GLOB);

  await submitSourceAndExpectListed(page, SOURCE_ID);
  // The schema is the source's own declaration, answered without its server; the tables come
  // from the source's pgwire-file server, so wait until it serves (any error but STARTING ends
  // the wait at once, naming it).
  expect(await waitForSourceServing(page, SOURCE_ID, SCHEMA_NAME, 180000)).toContain("customers");

  // ── 2. Open table form and verify Northwind tables are enumerated ─────────
  await openRegisterForm(page, SOURCE_ID, await getDomainId());

  // The Northwind glob resolves to exactly one schema, which the form takes for itself: no
  // Schema field (REQ-2234). The Tables field lists its tables.
  await expect(page.getByTestId("register-table-schema-select")).toHaveCount(0);
  const field = page.getByTestId("register-tables-field").getByRole("combobox");
  await expect(field).toBeEnabled({ timeout: 60000 });
  await field.click();
  await expect(page.getByRole("option", { name: /^customers/ })).toBeVisible({ timeout: 30000 });
  const tableOptions = await listedTableNames(page);
  await page.keyboard.press("Escape");

  expect(tableOptions).toContain("customers");
  expect(tableOptions).toContain("orders");
  expect(tableOptions).toContain("products");

  // ── 3. Register 'customers' table via GQL ────────────────────────────────
  const domainId = await getDomainId();
  const registerResult = await gql(
    `mutation R($input: TableInput!) { registerTable(input: $input) { success message } }`,
    {
      input: {
        sourceId: SOURCE_ID,
        domainId,
        schemaName: SCHEMA_NAME,
        tableName: "customers",
        // This attempt's own model name: an earlier attempt's retired customers keeps its name in
        // the domain (REQ-2248).
        alias: `e2e_${STAMP}_customers`,
        columns: CUSTOMERS_COLUMNS,
      },
    },
  );

  expect(
    registerResult.errors,
    `registerTable errors: ${JSON.stringify(registerResult.errors)}`,
  ).toBeUndefined();
  expect(
    registerResult.data?.registerTable?.success,
    `registerTable: ${JSON.stringify(registerResult.data?.registerTable)}`,
  ).toBe(true);

  await page.goto("/tables");
  await page.waitForSelector(".page-header", { timeout: 15000 });

  await expect(page.locator(".data-table").getByText(`e2e_${STAMP}_customers`)).toBeVisible({
    timeout: 15000,
  });

  // ── 4. Query customers via GQL data endpoint ──────────────────────────────
  // Domain prefix (e.g. "pet-store" → "ps__") is prepended to the field name.
  const introRes = await fetch(`${BACKEND_URL}/data/graphql`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ query: `{ __schema { queryType { fields { name } } } }` }),
  });
  const introData = await introRes.json();
  const allFields: string[] =
    introData.data?.__schema?.queryType?.fields?.map((f: { name: string }) => f.name) ?? [];
  const customersField = allFields.find(
    (f) =>
      f.toLowerCase().includes(STAMP) &&
      f.toLowerCase().endsWith("customers") &&
      !f.toLowerCase().includes("aggregate"),
  );
  expect(
    customersField,
    `customers field not found in schema. Available: ${allFields.join(", ")}`,
  ).toBeDefined();

  const dataRes = await fetch(`${BACKEND_URL}/data/graphql`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ query: `{ ${customersField} { customerId companyName } }` }),
  });
  const queryResult = await dataRes.json();
  expect(queryResult.errors, `query errors: ${JSON.stringify(queryResult.errors)}`).toBeUndefined();
  const rows: Array<{ customerId: string; companyName: string }> =
    queryResult.data?.[customersField!] ?? [];
  expect(rows.length).toBeGreaterThan(0);
  expect(rows[0].customerId).toBeDefined();
});
