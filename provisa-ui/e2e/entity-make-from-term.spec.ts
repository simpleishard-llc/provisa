// Copyright (c) 2026 SimpleIsHard LLC
// Canary: 1e6c9b47-8a25-4d3f-b7e0-c4f2a9d81b56
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2281 (amended 2026-12-01): an entity is made from its term's panel on the Ontology page.
// Make an entity opens a dialog listing the term's groundings at their suggested roles, laid out
// at 1280 and 1900 wide with nothing pushing the page wider than the window; a term that is an
// entity shows Open entity, which opens the entity's panel on the Entities page. The term the
// harness opens is its own first term; whether it is an entity, and its groundings, are the
// routes' answers. Amended 2026-12-02: an identifier's kind is a select of the org's known kinds,
// an integer key column is offered no role (there is no surrogate role) and starts as not a source,
// and a foreign key is not listed (amended 2026-12-10: nor a number, date, time, timestamp or
// boolean column; the entity's page shows a foreign key under Refers to this entity). Amended
// 2026-12-03: an alias text column shows its separator, and an alias array column shows that it is
// read as a list. Amended 2026-12-03 (keyed entities): an integer key column is offered only the
// authoritative key, and a term whose one grounding is its table's key is made a keyed entity.
// Amended 2026-12-08 (NOT A SOURCE IS KEPT): a column nobody has decided on starts Undecided, apart
// from Not a source, which withdraws it.

import { test, expect, type Page } from "./coverage";
import { clickHeadAction } from "./source-to-query-helpers";

test.describe.configure({ timeout: 180_000 });

// The page reads a term again on its own: a route still answering when a test ends is waited for.
test.afterEach(({ page }) => page.unrouteAll({ behavior: "wait" }));

const SHOTS = process.env.PROVISA_RENDER_DIR;

const GROUNDINGS = (termId: number) => ({
  term_id: termId,
  entity: null,
  can_create: true,
  hidden_groundings: 1,
  kinds: [
    { id: "email_address", label: "Email address", numeric: false },
    { id: "lei", label: "lei", numeric: false },
  ],
  groundings: [
    {
      term_id: termId,
      term_name: "party",
      domain_id: "crm",
      table_id: 1,
      table_name: "customers",
      column_name: "email",
      data_type: "varchar",
      integer: false,
      text: true,
      key: false,
      role: null,
      key_space: null,
      separator: null,
      text_array: false,
      suggested: { role: "identifier", key_space: "email_address" },
      source: false,
      not_a_source: "role_unconfirmed",
      references: null,
    },
    {
      term_id: termId,
      term_name: "party",
      domain_id: "crm",
      table_id: 1,
      table_name: "customers",
      column_name: "full_name",
      data_type: "varchar",
      integer: false,
      text: true,
      key: false,
      role: null,
      key_space: null,
      separator: null,
      text_array: false,
      suggested: { role: "name", key_space: null },
      source: false,
      not_a_source: "role_unconfirmed",
      references: null,
    },
    {
      term_id: termId,
      term_name: "party",
      domain_id: "crm",
      table_id: 1,
      table_name: "customers",
      column_name: "id",
      data_type: "integer",
      integer: true,
      text: false,
      key: true,
      role: null,
      key_space: null,
      separator: null,
      text_array: false,
      suggested: null,
      source: false,
      not_a_source: "role_unconfirmed",
      references: null,
    },
    // REQ-2281 (amended 2026-12-10): a date column takes no role, so it is not listed.
    {
      term_id: termId,
      term_name: "party",
      domain_id: "crm",
      table_id: 1,
      table_name: "customers",
      column_name: "born",
      data_type: "date",
      integer: false,
      text: false,
      value_kind: true,
      key: false,
      role: null,
      key_space: null,
      separator: null,
      text_array: false,
      suggested: null,
      source: false,
      not_a_source: "role_unconfirmed",
      references: null,
    },
    // REQ-2281 (amended 2026-12-03): an alias text column split on its separator, and an alias
    // array column read one alias per element.
    {
      term_id: termId,
      term_name: "party",
      domain_id: "crm",
      table_id: 1,
      table_name: "customers",
      column_name: "aka",
      data_type: "varchar",
      integer: false,
      text: true,
      role: "alias",
      key_space: null,
      separator: ";",
      text_array: false,
      suggested: { role: "name", key_space: null },
      source: true,
      not_a_source: null,
      references: null,
    },
    {
      term_id: termId,
      term_name: "party",
      domain_id: "crm",
      table_id: 1,
      table_name: "customers",
      column_name: "akas",
      data_type: "text[]",
      integer: false,
      text: true,
      role: "alias",
      key_space: null,
      separator: null,
      text_array: true,
      suggested: { role: "name", key_space: null },
      source: true,
      not_a_source: null,
      references: null,
    },
    {
      term_id: termId,
      term_name: "party",
      domain_id: "sales",
      table_id: 2,
      table_name: "orders",
      column_name: "customer_id",
      data_type: "integer",
      integer: true,
      text: false,
      key: false,
      role: null,
      key_space: null,
      separator: null,
      text_array: false,
      suggested: null,
      source: false,
      not_a_source: "foreign_key",
      references: {
        entity: "party",
        relationship: "orders-customers",
        table_name: "customers",
        column_name: "id",
      },
    },
  ],
});

/** Answer every term's detail as the harness does, with ``entity`` and the right to make one. */
async function termsAre(page: Page, entity: string | null) {
  await page.route(/\/admin\/glossary\/terms\/\d+$/, async (route) => {
    if (route.request().method() !== "GET") return route.continue();
    const response = await route.fetch();
    const body = await response.json();
    await route.fulfill({ response, json: { ...body, entity, can_make_entity: entity === null } });
  });
  await page.route(/\/admin\/entities\/terms\/\d+\/groundings$/, (route) => {
    const termId = Number(route.request().url().split("/").at(-2));
    return route.fulfill({ json: GROUNDINGS(termId) });
  });
}

async function openFirstTerm(page: Page) {
  await page.goto("/context/ontology?panel=terms");
  const first = page.locator("[data-testid^='glossary-item-']").first();
  await expect(first).toBeVisible({ timeout: 90_000 });
  await first.click();
  await expect(page.getByTestId("glossary-panel-actions")).toBeVisible();
}

for (const width of [1280, 1900]) {
  test(`Make an entity lists the term's groundings at ${width}px`, async ({ page }, testInfo) => {
    await termsAre(page, null);
    await page.setViewportSize({ width, height: 900 });
    await openFirstTerm(page);
    await page.getByTestId("term-make-entity").click();
    const form = page.getByTestId("term-entity-form");
    await expect(form).toBeVisible();
    await expect(page.getByTestId("term-entity-role-1.email")).toHaveValue("Identifier");
    await expect(page.getByTestId("term-entity-kind-1.email")).toHaveValue("email_address");
    await expect(page.getByTestId("term-entity-role-1.full_name")).toHaveValue("Name");
    await expect(page.getByTestId("term-entity-role-1.id")).toHaveValue("Undecided");
    await expect(page.getByTestId("term-entity-kind-1.id")).toHaveCount(0);
    // REQ-2281 (amended 2026-12-10): only the columns that can take a role are listed: no
    // foreign key (the entity's page shows it under Refers to this entity) and no date column.
    await expect(page.getByTestId("term-entity-grounding-2.customer_id")).toHaveCount(0);
    await expect(page.getByTestId("term-entity-grounding-1.born")).toHaveCount(0);
    await expect(page.getByTestId("term-entity-role-1.aka")).toHaveValue("Alias");
    await expect(page.getByTestId("term-entity-separator-1.aka")).toHaveValue(";");
    await expect(page.getByTestId("term-entity-role-1.akas")).toHaveValue("Alias");
    await expect(page.getByTestId("term-entity-alias-list-1.akas")).toHaveValue(
      "A list: one alias per element",
    );
    await expect(page.getByTestId("term-entity-separator-1.akas")).toHaveCount(0);
    await expect(page.getByTestId("term-entity-hidden")).toBeVisible();
    await expect(page.getByTestId("term-entity-submit")).toBeVisible();
    if (SHOTS) await page.screenshot({ path: `${SHOTS}/make-entity-${width}.png` });
    await testInfo.attach(`make-entity-${width}.png`, {
      body: await page.screenshot({ fullPage: false }),
      contentType: "image/png",
    });
    const overflow = await page.evaluate(
      () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
    );
    expect(overflow, "page wider than the window").toBeLessThanOrEqual(0);
  });
}

/** REQ-2281 (amended 2026-12-03): the pet store's inquiry, which has no name: one grounding, its
 * table's integer key. */
const INQUIRY_GROUNDINGS = (termId: number) => ({
  ...GROUNDINGS(termId),
  hidden_groundings: 0,
  groundings: [
    {
      ...GROUNDINGS(termId).groundings[2],
      term_name: "inquiry",
      domain_id: "pet-store",
      table_name: "inquiries",
      data_type: "bigint",
    },
  ],
});

for (const width of [1280, 1900]) {
  test(`Make an entity offers a key the authoritative key at ${width}px`, async ({
    page,
  }, testInfo) => {
    await termsAre(page, null);
    await page.route(/\/admin\/entities\/terms\/\d+\/groundings$/, (route) => {
      const termId = Number(route.request().url().split("/").at(-2));
      return route.fulfill({ json: INQUIRY_GROUNDINGS(termId) });
    });
    await page.setViewportSize({ width, height: 900 });
    await openFirstTerm(page);
    await page.getByTestId("term-make-entity").click();
    const role = page.getByTestId("term-entity-role-1.id");
    await expect(role).toHaveValue("Undecided");
    await role.click();
    await page.getByRole("option", { name: "Authoritative key" }).click();
    await expect(role).toHaveValue("Authoritative key");
    await expect(page.getByTestId("term-entity-kind-1.id")).toHaveCount(0);
    await testInfo.attach(`make-keyed-entity-${width}.png`, {
      body: await page.screenshot({ fullPage: false }),
      contentType: "image/png",
    });
    const overflow = await page.evaluate(
      () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
    );
    expect(overflow, "page wider than the window").toBeLessThanOrEqual(0);
  });
}

test("Open entity opens the term's entity on the Entities page", async ({ page }) => {
  await termsAre(page, "party");
  await page.route(
    (url) => url.pathname === "/admin/entities",
    (route) => route.fulfill({ json: { can_create: false, entities: [] } }),
  );
  await openFirstTerm(page);
  await expect(page.getByTestId("term-make-entity")).toHaveCount(0);
  await clickHeadAction(page.getByTestId("term-open-entity"));
  await expect(page).toHaveURL(/\/context\/entities\?entity=party/);
});
