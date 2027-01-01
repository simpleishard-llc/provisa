// Copyright (c) 2026 Kenneth Stott
// Canary: 6889fd4a-055f-46a3-8737-883e85f84bf4
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// The three screens of the source-to-query e2e (REQ-1671), as steps both lanes' specs share:
// the Sources form, the Register Table form, and the SQL page's results grid.

import type { Locator } from "@playwright/test";
import { answersTo } from "./response-body";
import { BACKEND_URL, expect, type Page } from "./coverage";
import { retireSourceTables, type AdminGql } from "./retire-source-tables";

export const DOMAIN = "pet-store"; // shipped by both lanes' configs; its SQL schema is pet_store

export async function openSourcesForm(page: Page) {
  await page.goto("/sources");
  // /sources sits behind a CapabilityGate — the header renders once the identity bootstrap resolves.
  await page.waitForSelector(".page-header", { timeout: 60000 });
  // the form's own default type: a spec sets its kind on the form's Type field (selectOption)
  await addSourceOfType(page, "postgresql");
}

/** "+ Source" opens the type picker first; choosing `type` there opens the create form with it. */
export async function addSourceOfType(page: Page, type: string) {
  await page.getByTestId("sources-add-toggle").click();
  // a type chosen before is listed under Recent too: either row picks it
  await page.getByTestId(`source-type-option-${type}`).first().click();
  await page.waitForSelector(".form-card", { timeout: 5000 });
}

// The cache TTL a spec asked for while filling the short create step, by page: the step asks
// only what a source needs in order to exist, so the TTL is set in the new source's edit form,
// opened from its read view (submitSourceAndExpectListed), unless the step itself shows the field.
const askedCacheTtl = new WeakMap<Page, number>();

/** Give a new source the cache TTL its tables need (REQ-1907): a source the engine serves from a
 *  replica must have a landing clock before a table is registered. A kind that cannot exist
 *  without one shows the field in the create step, and it is filled there; for any other kind
 *  it is set, right after the source is created, in its edit form. */
export async function setSourceCacheTtl(page: Page, seconds: number) {
  // The panel is open with no toggle wherever it is shown.
  if ((await page.getByTestId("source-load-management-panel").count()) === 0) {
    askedCacheTtl.set(page, seconds);
    return;
  }
  await fillLandingClock(page, seconds);
}

/** REQ-2492: the landing clock in the open Load panel, once the server has said the kind's reach:
 *  the Cache TTL, or for a pushed kind its push cadence in that place; a pushed kind with no
 *  cadence (a listener's, a checker's) has neither, and nothing is filled. */
async function fillLandingClock(page: Page, seconds: number) {
  await expect(page.getByTestId("source-reach-label")).toBeVisible({ timeout: 60000 });
  const clock = page.getByTestId("cache-ttl-input").or(page.getByTestId("push-cadence-input"));
  if ((await clock.count()) > 0) await clock.fill(String(seconds));
}

/** Retire every table in service on the sources the tests registered on this worker's backend.
 * The sources themselves stay (REQ-2248: a source holding a table, retired or not, is kept).
 *
 * For a spec's teardown, BEFORE it takes its stack down. A table left in service against a
 * server that is gone is not inert: the backend goes on building its replica for as long as it
 * is served -- the hiveserver2 case's table was retried 29 times over the remaining 83 minutes
 * of the core lane, each with a refused connection and a traceback (run 37918605161) -- and
 * every read of the whole model meets it. A retired table is no longer served.
 *
 * The tests' sources are told from the model's own by their ids: `e2e_<kind>_<13-digit stamp>`,
 * which no source of the demo model has. */
export async function retireTestSourcesTables(baseUrl: string = BACKEND_URL): Promise<string[]> {
  const gql = adminGql(baseUrl);
  const listed = await gql("{ sources { id } }");
  if (listed.errors)
    throw new Error(`sources could not be listed: ${JSON.stringify(listed.errors)}`);
  const mine = ((listed.data?.sources ?? []) as Array<{ id: string }>)
    .map((s) => s.id)
    .filter((id) => /^e2e_[a-z0-9_]+_\d{13}$/.test(id));
  for (const id of mine) await retireSourceTables(gql, id);
  return mine;
}

/** One admin GraphQL document posted to the backend at `baseUrl` as org_admin, its parsed body. */
function adminGql(baseUrl: string): AdminGql {
  return async (query: string, variables: Record<string, unknown> = {}) => {
    const res = await fetch(`${baseUrl}/admin/graphql`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "x-provisa-role": "org_admin" },
      body: JSON.stringify({ query, variables }),
    });
    if (!res.ok) throw new Error(`admin GraphQL answered ${res.status}: ${await res.text()}`);
    return res.json();
  };
}

/** Retire the tables of one source a test created (retireSourceTables), on the backend at
 * `baseUrl`, leaving the source. For a test's own cleanup of what it registered. */
export async function retireTestSourceTables(
  sourceId: string,
  baseUrl: string = BACKEND_URL,
): Promise<void> {
  await retireSourceTables(adminGql(baseUrl), sourceId);
}

// A source form field, by its label. The sources list behind the form has sortable column headers
// whose buttons are labelled "Host, not sorted", "Port, ...", "Database, ...", so a label alone
// names two elements once a source is listed (UI e2e Trino lane on v0.1.0-alpha.477: "strict mode
// violation: getByLabel(/^Host/) resolved to 2 elements"). Narrow a label locator with
// `.and(page.locator(FORM_FIELD))`.
export const FORM_FIELD = "input, select, textarea";

/** A data-quality checker source's connection (#276): the pgwire endpoint of the backend at
 * ``backendUrl``, entered as any database's is. Each backend serves pgwire at its HTTP port + 5
 * (playwright.config.ts's port block); with no auth provider pgwire trusts the account, so no
 * password is entered. */
export async function fillCheckerConnection(page: Page, backendUrl: string = BACKEND_URL) {
  const pgwirePort = Number(new URL(backendUrl).port) + 5;
  await page.getByLabel(/^Host/).and(page.locator(FORM_FIELD)).fill("localhost");
  await page.getByLabel(/^Port/).and(page.locator(FORM_FIELD)).fill(String(pgwirePort));
  await page.getByLabel(/^Username/).fill("org_admin");
  await page
    .getByLabel(/^Database/)
    .and(page.locator(FORM_FIELD))
    .fill("provisa");
}

/** The (...) More actions button whose menu holds `action`, or null when the action stands in its
 * row. A panel head and a page header overflow alike (OverflowRow, REQ-2277), and a head may have
 * more than one (...): the menu names its own. */
async function menuButtonOf(action: Locator, timeout: number): Promise<Locator | null> {
  const id = await action.evaluate(
    (el) => {
      const menu = el.closest(
        "[data-testid='panel-actions-menu'], [data-testid='page-actions-menu']",
      );
      return menu === null ? null : menu.getAttribute("aria-labelledby");
    },
    undefined,
    { timeout },
  );
  return id === null ? null : action.page().locator(`[id="${id}"]`);
}

/** Bounds one look at a head, or one try of an action in it: the head may lay itself out again
 * meanwhile, and the next look follows it. */
const HEAD_LOOK_MS = 2000;
/** Bounds the click itself, whose answer includes what the page draws for it. */
const HEAD_CLICK_MS = 10000;

/** Brings an action of a detail panel's head into view, wherever the head has it. The head is one
 * line that never wraps (REQ-2277, PANEL HEAD OVERFLOW): beside a long name, the actions that do
 * not fit are in its (...) More actions menu, in the page but hidden while the menu is closed. An
 * action moves between the two as the head's name, labels and width change, so this looks again
 * until it holds. Name `action` from the page: the menu is drawn outside the panel. */
export async function revealHeadAction(action: Locator, timeout = 60000): Promise<void> {
  await expect(async () => {
    const more = await menuButtonOf(action, HEAD_LOOK_MS);
    if (more !== null) {
      const open = await more.getAttribute("aria-expanded", { timeout: HEAD_LOOK_MS });
      if (open !== "true") await more.click({ timeout: HEAD_LOOK_MS });
    }
    await expect(action).toBeVisible({ timeout: HEAD_LOOK_MS });
  }).toPass({ timeout });
}

/** Clicks an action of a detail panel's head or a page's header, in its row or in its (...) menu
 * (revealHeadAction). */
export async function clickHeadAction(action: Locator, timeout = 60000): Promise<void> {
  await expect(async () => {
    await revealHeadAction(action, timeout);
    // A trial first: only a click that can land is made, so none is made twice.
    await action.click({ trial: true, timeout: HEAD_LOOK_MS });
    await action.click({ timeout: HEAD_CLICK_MS });
  }).toPass({ timeout });
}

/** Waits until a detail panel's head offers an action, in its row or behind its (...) button. */
export async function headActionOffered(action: Locator, timeout = 60000): Promise<void> {
  await expect(async () => {
    const more = await menuButtonOf(action, HEAD_LOOK_MS);
    await expect(more ?? action).toBeVisible({ timeout: HEAD_LOOK_MS });
  }).toPass({ timeout });
}

/** `setupFlow: false` for a type whose tables Provisa itself produces (Data Profiler, Great
 * Expectations, Soda): REQ-2234 (amended 2026-11-27) gives it no setup flow, so the new source's
 * panel opens straight on its read view. */
export async function submitSourceAndExpectListed(
  page: Page,
  sourceId: string,
  { setupFlow = true }: { setupFlow?: boolean } = {},
) {
  await page.getByTestId("sources-submit").click();
  await expect(page.locator(".data-table td").filter({ hasText: sourceId })).toBeVisible({
    timeout: 60000,
  });
  // The row is listed as soon as the create returns, before the settings saved with it (cache,
  // Replicate, region...) -- each of which rebuilds the model. The create is done when the new
  // source's panel opens; a step that navigates before then waits behind those rebuilds (run
  // 40227062159: the next page's tables query outlasted its 15 s).
  // REQ-2234 / REQ-2262: the panel opens first on the source's setup, at its "Register tables"
  // step; Finish later shows the source, saved, in its read view (REQ-1974).
  if (setupFlow) {
    await clickHeadAction(page.getByTestId("source-setup-finish-later"));
  } else {
    await expect(page.getByTestId("source-setup-finish-later")).toHaveCount(0);
  }
  const edit = page.getByTestId("source-detail-edit");
  await headActionOffered(edit);
  const seconds = askedCacheTtl.get(page);
  if (seconds === undefined) return;
  askedCacheTtl.delete(page);
  // The new source is selected and read, everything else at defaults: Edit opens its form.
  // The edit form is in sections; the cache TTL is on the Load and timeliness one.
  await clickHeadAction(edit);
  const save = page.getByTestId("sources-edit-submit");
  await expect(save).toBeVisible({ timeout: 60000 });
  await page.getByTestId("source-section-load").click();
  await fillLandingClock(page, seconds);
  await save.click();
  // Saved: the panel shows the source's detail again.
  await headActionOffered(edit);
}

/** Open Register tables on a source and define a table there (REQ-2234): what it reads is typed,
 * and its columns are read from the source. */
export async function openTableDefinition(
  page: Page,
  sourceId: string,
  sourceType: string,
  domain: string = DOMAIN,
) {
  await openRegisterForm(page, sourceId, domain);
  await page
    .getByTestId(`register-table-${sourceType}-mode`)
    .getByText("Defined here", { exact: true })
    .click();
  await expect(page.getByTestId("schema-discovery")).toBeVisible({ timeout: 10000 });
}

/** Opens the Tables page and waits for its header. The header renders once the first TablesQuery
 * answers (TablesPage's initial-load gate). Right after a registration or a save it runs beside
 * every worker's after-answer pass (names table, role warm-up): measured at 7-16s on a shared CI
 * runner, 6.4-7.0s server wait and ~15s from goto to the query on the swap lane (run 45170347899,
 * saphana), and a 9.3s TablesQuery after a kafka table's save (run 49739230311). The same 60s
 * openSourcesForm gives it. */
export async function openTablesPage(page: Page) {
  await page.goto("/tables");
  await page.waitForSelector(".page-header", { timeout: 60000 });
}

/** Opens the Tables page's Register Table form, nothing chosen in it. */
export async function openTablesAddForm(page: Page) {
  await openTablesPage(page);
  await page.getByTestId("tables-add-toggle").click();
  await page.waitForSelector(".form-card", { timeout: 5000 });
}

export async function openRegisterForm(page: Page, sourceId: string, domain: string = DOMAIN) {
  await openTablesAddForm(page);
  // Apollo may serve the sources list from cache first; the new source arrives with the refetch.
  await expect(
    page.getByTestId("register-table-source-select").locator(`option[value='${sourceId}']`),
  ).toHaveCount(1, { timeout: 30000 });
  await page.getByTestId("register-table-source-select").selectOption(sourceId);
  await expect(
    page.getByTestId("register-table-domain-select").locator(`option[value='${domain}']`),
  ).toHaveCount(1, { timeout: 30000 });
  await page.getByTestId("register-table-domain-select").selectOption(domain);
}

/** Create a domain of the test's own (REQ-1933: a table's SQL address is unique in its domain, so
 * a case that registers a table the shipped model already has registers it somewhere else). */
export async function createDomain(page: Page, id: string): Promise<void> {
  const res = await page.request.post("/admin/graphql", {
    data: {
      query:
        "mutation($id: String!) { createDomain(input: { id: $id, description: $id }) { success message } }",
      variables: { id },
    },
  });
  expect(res.ok(), await res.text()).toBeTruthy();
  const result = (await res.json()).data.createDomain;
  expect(result.success, result.message).toBeTruthy();
}

/** The general bound on a source's own server answering after its source is saved. */
export const SOURCE_SERVING_BUDGET_MS = 15 * 60 * 1000;

/** AskAmerica's bound: its server answers within a minute of the save; later is a defect. */
export const ASKAMERICA_SERVING_BUDGET_MS = 60 * 1000;

/**
 * Wait until a source's own server lists the tables of `schema`. While it starts, the listing
 * answers `STARTING:` (the port is not open, or the catalog is being prepared) and is asked
 * again, as the Register Table form does. Any other error ends the wait at once with that error:
 * a server that exited or could not prepare its catalog is never waited out. The schema list is
 * no use here: a source that declares its schemas answers it without its server.
 */
export async function waitForSourceServing(
  page: Page,
  sourceId: string,
  schema: string,
  budgetMs = SOURCE_SERVING_BUDGET_MS,
): Promise<string[]> {
  const deadline = Date.now() + budgetMs;
  let last = "";
  for (;;) {
    const res = await page.request.post("/admin/graphql", {
      data: {
        query:
          "query($sourceId: String!, $schema: String!) { availableTables(sourceId: $sourceId, schemaName: $schema) { name } }",
        variables: { sourceId, schema },
      },
    });
    expect(res.ok(), await res.text()).toBeTruthy();
    const body = await res.json();
    if (!body.errors?.length) {
      return (body.data.availableTables as { name: string }[]).map((t) => t.name);
    }
    const message = body.errors.map((e: { message: string }) => e.message).join("; ");
    if (!message.includes("STARTING:")) {
      throw new Error(`source ${sourceId} is not serving: ${message}`);
    }
    if (message !== last) {
      console.log(`[${new Date().toISOString()}] ${message}`);
      last = message;
    }
    if (Date.now() >= deadline) {
      throw new Error(`source ${sourceId} was still starting after ${budgetMs} ms: ${message}`);
    }
    await page.waitForTimeout(5000);
  }
}

/** Escapes `text` for use in a RegExp. */
const escaped = (text: string) => text.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");

/** REQ-2234: Register Table's one Tables field, the standard multi-select. */
export function tablesField(page: Page) {
  return page.getByTestId("register-tables-field").getByRole("combobox");
}

/** The Tables field's option for `table` in its open list. A native `<option>` (the Source
 * select's, whose source id can equal a table's name) is not one of them. */
export function tableOption(page: Page, table: string) {
  return page
    .getByRole("option", { name: new RegExp(`^${escaped(table)}`) })
    .and(page.locator("[data-combobox-option]"));
}

/** The names the Tables field's open list offers. An option's text is the table's name, followed
 * by Register where it needs input. */
export async function listedTableNames(page: Page): Promise<string[]> {
  return page
    .locator("[data-combobox-option]")
    .evaluateAll((opts) => opts.map((o) => (o.textContent ?? "").replace(/Register$/, "")));
}

/** Waits until the source's schemas have answered. The Schema field is shown, disabled, while
 * they load, and is gone once they answer with one schema (REQ-2234): whether it is asked is
 * known only after the load. */
export async function schemasLoaded(page: Page, timeout = 120000): Promise<void> {
  await expect(
    page.getByTestId("register-table-schema-select").and(page.locator(":disabled")),
  ).toHaveCount(0, { timeout });
}

/**
 * Opens a list row's detail panel. The click lands on the row's first own cell: a list whose rows
 * can be selected (REQ-2240) puts a checkbox cell first, which keeps its click to itself, and the
 * row's centre can land on a cell's own control (a tag button).
 */
export async function openListRow(row: Locator): Promise<void> {
  await row.locator("td:not(.list-select)").first().click();
}

/**
 * Opens a list row's detail panel unless it is already open. REQ-2260: a list page reopens the
 * detail its viewer left open (kept across reloads), and a click on the open item's row closes it.
 * A row's `aria-selected` says whether its detail is the open one.
 */
export async function openListRowDetail(row: Locator): Promise<void> {
  await row.waitFor();
  if ((await row.getAttribute("aria-selected")) !== "true") await openListRow(row);
}

// The table the last pick named: Register goes on with it (picked, or registered on its own).
let pickedTable: string | null = null;

/**
 * Pick a schema (where the source has more than one) and a table in the Tables field, waiting
 * for each to be introspected from the source. A table discovery says needs input is offered
 * but cannot be picked: it is registered on its own by its option's Register (continueRegister).
 */
export async function pickSchemaAndTable(page: Page, schema: string, table: string) {
  await expect(page.getByTestId("register-tables-field")).toBeVisible({ timeout: 120000 });
  const schemaSelect = page.getByTestId("register-table-schema-select");
  await schemasLoaded(page);
  if ((await schemaSelect.count()) > 0) {
    await expect(schemaSelect.locator(`option[value='${schema}']`)).toHaveCount(1, {
      timeout: 120000,
    });
    if ((await schemaSelect.inputValue()) !== schema) await schemaSelect.selectOption(schema);
  }
  await pickTable(page, table);
}

/** Picks `table` in the Tables field once its columns are read; one that needs input is left
 * for its own Register. */
export async function pickTable(page: Page, table: string) {
  const field = tablesField(page);
  await expect(field).toBeEnabled({ timeout: 120000 });
  await field.click();
  // REQ-2367: the list shows at most 100 options and says how many more match; a source with more
  // tables (Prometheus serves a few hundred metrics) lists `table` only once typing narrows it.
  await field.fill(table);
  const option = tableOption(page, table);
  const onItsOwn = page.getByTestId(`option-action-${table}`);
  // Read: it can be picked, or it carries its own Register.
  await expect(option.and(page.locator(":not([data-combobox-disabled])")).or(onItsOwn)).toBeVisible(
    { timeout: 120000 },
  );
  if ((await onItsOwn.count()) === 0) await option.click();
  await page.keyboard.press("Escape");
  pickedTable = table;
}

/** Whether `table` is picked in the Tables field (shown as a pill). */
async function isPicked(page: Page, table: string): Promise<boolean> {
  const pills = page.getByTestId("register-tables-field").locator(".mantine-Pill-label");
  return (await pills.filter({ hasText: new RegExp(`^${escaped(table)}$`) }).count()) > 0;
}

/** Waits until discovery has found each named column. Register Table lists no columns
 * (REQ-2234): they are read from the server, as the Tables field reads them. */
export async function expectDiscoveredColumns(page: Page, names: string[], timeout = 60000) {
  if ((await page.locator('[data-testid^="register-table-col-selected-"]').count()) > 0) {
    for (const name of names) {
      await expect(page.getByTestId(`register-table-col-selected-${name}`)).toBeVisible({
        timeout,
      });
    }
    return;
  }
  const found = await columnsOf(page, pickedTable as string, timeout);
  for (const name of names) expect(found, `discovery found no column ${name}`).toContain(name);
}

/** How many columns discovery found for the table picked. */
export async function discoveredColumnCount(page: Page): Promise<number> {
  const query = page.locator('[data-testid^="register-table-col-selected-"]');
  if ((await query.count()) > 0) return query.count();
  return (await columnsOf(page, pickedTable as string, 30000)).length;
}

/**
 * One admin GraphQL read issued BY THE PAGE (its own fetch, same origin), parsed. A read about what
 * the form shows must reach the backend the page itself talks to: a spec that points the page at
 * another backend with `page.route()` (the Trino lane's routeToTrinoBackend, engine-swap's reboot
 * backend) rewrites only requests the page issues. `page.request` is a separate APIRequestContext
 * that `page.route()` never intercepts, so a read through it asks the default backend, which has
 * never heard of a source the page created on the routed one.
 */
async function pageGraphql(
  page: Page,
  query: string,
  variables: Record<string, unknown>,
): Promise<{ data?: Record<string, unknown> | null; errors?: { message: string }[] }> {
  return page.evaluate(
    async ({ query, variables }) => {
      const res = await fetch("/admin/graphql", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ query, variables }),
      });
      return res.json();
    },
    { query, variables },
  );
}

/** The columns discovery gives `table` of the source and schema chosen on the form. */
async function columnsOf(page: Page, table: string, timeout: number): Promise<string[]> {
  const sourceId = await page.getByTestId("register-table-source-select").inputValue();
  const schemaSelect = page.getByTestId("register-table-schema-select");
  const schemaName =
    (await schemaSelect.count()) > 0
      ? await schemaSelect.inputValue()
      : (await availableSchemas(page, sourceId))[0];
  const deadline = Date.now() + timeout;
  for (;;) {
    const body = await pageGraphql(
      page,
      "query($s: String!, $sc: String!, $t: String!) { availableColumnsMetadata(sourceId: $s, schemaName: $sc, tableName: $t) { name } }",
      { s: sourceId, sc: schemaName, t: table },
    );
    const cols = body.data?.availableColumnsMetadata as { name: string }[] | null | undefined;
    if (cols && cols.length > 0) return cols.map((c) => c.name);
    if (Date.now() >= deadline) {
      const errors = (body.errors ?? []).map((e) => e.message).join("; ");
      throw new Error(
        `no columns discovered for ${table}` +
          ` (source ${sourceId}, schema ${schemaName})${errors ? `: ${errors}` : ""}`,
      );
    }
    await page.waitForTimeout(2000);
  }
}

async function availableSchemas(page: Page, sourceId: string): Promise<string[]> {
  const body = await pageGraphql(page, "query($s: String!) { availableSchemas(sourceId: $s) }", {
    s: sourceId,
  });
  expect(body.errors, JSON.stringify(body.errors)).toBeUndefined();
  return body.data?.availableSchemas as string[];
}

/**
 * What a test sets on a table's columns once it is registered. The short register step asks none
 * of it: it is set in the editor the step opens on the registered draft.
 */
export interface RegisteredColumnEdits {
  /** Columns declared the primary key (Columns > Type and keys). */
  primaryKey?: string[];
  /** An ingest source's per-column JSON paths (Columns > Naming). */
  paths?: Record<string, string>;
  /** The page size of the paging the table's source proposes (Load and timeliness > Paging). */
  pageSize?: number;
}

/**
 * REQ-1921: a table or view registered through the admin is live on registration. Asserts every
 * table matching ``match`` (a source's, or one table by name) is listed and none is withdrawn, and
 * returns how many matched.
 */
export async function expectRegisteredLive(
  page: Page,
  match: { sourceId?: string; tableName?: string },
  baseUrl = "",
): Promise<number> {
  const res = await page.request.post(`${baseUrl}/admin/graphql`, {
    data: { query: "{ tables { id sourceId tableName withdrawn } }" },
  });
  expect(res.ok(), await res.text()).toBeTruthy();
  const body = await res.json();
  expect(body.errors, JSON.stringify(body.errors)).toBeUndefined();
  const tables = body.data.tables as {
    id: number;
    sourceId: string;
    tableName: string;
    withdrawn: boolean;
  }[];
  const matched = tables.filter(
    (t) =>
      (match.sourceId === undefined || t.sourceId === match.sourceId) &&
      (match.tableName === undefined || t.tableName === match.tableName),
  );
  expect(matched.length, `no registered table matches ${JSON.stringify(match)}`).toBeGreaterThan(0);
  expect(
    matched.filter((t) => t.withdrawn).map((t) => t.tableName),
    "a registered table is live, never withdrawn",
  ).toEqual([]);
  return matched.length;
}

/**
 * Submit the registration form. A table that will be a replica, of a source that states no Cache
 * TTL under a ttl change signal, states one itself when it is registered (#208, REQ-1907): the form
 * asks for it then (register-table-cache-ttl), and nothing is registered until it has one.
 */
export async function submitRegister(page: Page, cacheTtlSeconds = 300): Promise<void> {
  await continueRegister(page, cacheTtlSeconds);
  await page.getByTestId("table-edit-save").click();
}

/**
 * Click `target` and return the parsed answer of the /admin/graphql operation it sends whose body
 * matches `operation`. The answer is read in the page, from a clone of the response the app's own
 * fetch receives (apolloClient.ts calls the global fetch on every request), not through
 * Response.json(): that reads Chromium's inspector cache, which evicted a 198-byte UpdateTable
 * answer the moment it landed while the Vite dev server streamed the next page's modules
 * (run 44756391787, "Request content was evicted from inspector cache").
 */
async function clickAndReadAdminAnswer(
  page: Page,
  target: Locator,
  operation: RegExp,
): Promise<{ errors?: unknown; data: Record<string, unknown> }> {
  await page.evaluate(
    ({ source, flags }) => {
      const pattern = new RegExp(source, flags);
      const w = window as unknown as { __adminAnswer?: string; fetch: typeof fetch };
      delete w.__adminAnswer;
      const original = w.fetch;
      w.fetch = async (input, init) => {
        const response = await original(input, init);
        const sent = typeof init?.body === "string" ? init.body : "";
        if (String(input).includes("/admin/graphql") && pattern.test(sent)) {
          w.fetch = original;
          w.__adminAnswer = await response.clone().text();
        }
        return response;
      };
    },
    { source: operation.source, flags: operation.flags },
  );
  await target.click();
  const answer = await page.waitForFunction(
    () => (window as unknown as { __adminAnswer?: string }).__adminAnswer,
    undefined,
    { timeout: 120000 },
  );
  return JSON.parse((await answer.jsonValue()) as string);
}

/**
 * Save the registration and wait for its answer, asserted whole. The registration rebuilds the
 * schemas before it answers, so a wait for what it lands (a row, a badge) starts here, not at the
 * click: on a busy runner the registration alone took 19.7 s of a 20 s wait (run 40177970935).
 */
export async function saveRegistration(page: Page): Promise<void> {
  // A table registered on its own is registered by this Save; one picked in the Tables field was
  // registered already, and this Save updates it.
  const body = await clickAndReadAdminAnswer(
    page,
    page.getByTestId("table-edit-save"),
    /RegisterTable\b|UpdateTable\b/,
  );
  expect(body.errors, JSON.stringify(body)).toBeUndefined();
  const answer = (body.data.registerTable ?? body.data.updateTable) as { success: boolean };
  expect(answer.success, JSON.stringify(body)).toBe(true);
}

/**
 * The register step's action, ending in the table's editor with its Save in view. A table picked
 * in the Tables field is registered with its defaults (REQ-2234), then opened in its panel's edit
 * form, where Save saves what the test sets. A table that needs input is registered on its own
 * from its option's Register, opened unsaved in the same edit form, where Save registers it
 * (REQ-2109); a Cache TTL its source does not state is given there.
 */
async function continueRegister(page: Page, cacheTtlSeconds: number): Promise<void> {
  // An authored table (a checker's, a query's) keeps its Continue.
  const authored = page.getByTestId("register-table-submit");
  if ((await authored.count()) > 0) {
    const cacheTtl = page.getByTestId("register-table-cache-ttl");
    if ((await cacheTtl.count()) > 0) await cacheTtl.fill(String(cacheTtlSeconds));
    await authored.click();
    await expect(page.getByTestId("table-edit-save")).toBeVisible({ timeout: 30000 });
    return;
  }
  const table = pickedTable as string;
  if (await isPicked(page, table)) {
    const sourceId = await page.getByTestId("register-table-source-select").inputValue();
    const body = await clickAndReadAdminAnswer(
      page,
      page.getByTestId("register-many-tables-submit"),
      /RegisterTables\b/,
    );
    expect(body.errors, JSON.stringify(body)).toBeUndefined();
    const outcomes = body.data.registerTables as { result: { success: boolean } }[];
    expect(
      outcomes.every((o) => o.result.success),
      JSON.stringify(body),
    ).toBe(true);
    await openTableEditor(page, sourceId, table);
    return;
  }
  await tablesField(page).click();
  await page.getByTestId(`option-action-${table}`).click();
  await expect(page.getByTestId("table-edit-save")).toBeVisible({ timeout: 30000 });
  // A table of a source that needs a Cache TTL for each table is given one before its Save.
  await page.getByTestId("table-section-load").click();
  const cacheTtl = page.getByLabel(/^Cache TTL/);
  if ((await cacheTtl.count()) > 0 && (await cacheTtl.inputValue()) === "")
    await cacheTtl.fill(String(cacheTtlSeconds));
  await page.getByTestId("table-section-identity").click();
}

/** Opens the registered table of `sourceId` named `table` in its panel's edit form. */
export async function openTableEditor(page: Page, sourceId: string, table: string) {
  await openTablesPage(page);
  const rows = page.locator(".data-table tbody tr").filter({ hasText: sourceId });
  const named = rows.filter({ hasText: new RegExp(table.replace(/_/g, "[_ ]?"), "i") });
  const row = (await named.count()) > 0 ? named.first() : rows.first();
  await row.waitFor({ timeout: 120000 });
  await openListRowDetail(row);
  await clickHeadAction(page.getByTestId("table-read-view-edit").first(), 15000);
  await expect(page.getByTestId("table-edit-save")).toBeVisible({ timeout: 30000 });
}

/**
 * Submit the registration, wait for the table's row in the tables list, and return the name a
 * SELECT addresses it by. The list shows the alias (the GraphQL name, camelCase under the default
 * convention); the SQL-plane name is its snake form, which the server reports as the last segment
 * of the table's dataset name (`provisa/<domain>/<sql name>`) — read from the server rather than
 * re-derived here, so the test asserts against the name that is actually served.
 */
export async function submitRegisterAndExpectListed(
  page: Page,
  sourceId: string,
  timeoutMs = 120000,
  // REQ-1730: `page.request` is a separate APIRequestContext that `page.route()` never intercepts
  // (only browser-initiated requests are routed — see engine-swap-helpers.ts's own comment on
  // reprovisionSourceOnEngine), so a caller that has routed `page`'s browser traffic at a NON-
  // default backend (the reboot harness) still needs this one call redirected explicitly. Empty
  // string (default) preserves the original relative-URL/Vite-proxied behavior for every other
  // caller unchanged.
  baseUrl = "",
  columns: RegisteredColumnEdits = {},
): Promise<string> {
  await continueRegister(page, 300);
  // What the test sets on its columns is set in the create form's Columns section, before the one
  // Save registers the table (REQ-2109).
  const paths = Object.entries(columns.paths ?? {});
  const primaryKey = columns.primaryKey ?? [];
  if (paths.length > 0 || primaryKey.length > 0) {
    await page.getByTestId("table-section-columns").click();
    for (const [column, path] of paths) {
      await page.getByTestId(`table-edit-col-path-${column}`).fill(path);
    }
    if (primaryKey.length > 0) {
      await page.getByTestId("column-tab-type").click();
      for (const column of primaryKey) {
        await page
          .getByTestId(`column-row-${column}`)
          .getByRole("checkbox", { name: "Primary Key" })
          .check();
      }
    }
  }
  if (columns.pageSize !== undefined) {
    await page.getByTestId("table-section-load").click();
    const paging = page.getByTestId("paging-field");
    await expect(paging).toBeVisible({ timeout: 30000 });
    await paging
      .getByRole("textbox", { name: "Page size", exact: true })
      .fill(String(columns.pageSize));
  }
  // The Save registers the table or updates the one registered from the Tables field; either
  // rebuilds the schemas before it answers (an update took 15-24 s on a CI runner, run
  // 43521446753), so the wait is for its answer, not a fixed time after the click.
  await saveRegistration(page);
  const row = page.locator(".data-table tbody tr").filter({ hasText: sourceId }).first();
  await expect(row).toBeVisible({ timeout: timeoutMs });
  await expect(page.getByTestId("table-edit-save")).toBeHidden({ timeout: 15000 });
  await expectRegisteredLive(page, { sourceId }, baseUrl);
  const res = await page.request.post(`${baseUrl}/admin/graphql`, {
    data: { query: "{ tables { sourceId dqDataset } }" },
  });
  expect(res.ok(), await res.text()).toBeTruthy();
  const tables = (await res.json()).data.tables as { sourceId: string; dqDataset: string | null }[];
  const mine = tables.find((t) => t.sourceId === sourceId);
  expect(mine?.dqDataset, `no dataset name reported for ${sourceId}`).toBeTruthy();
  return mine!.dqDataset!.split("/").pop()!;
}

/** The `path` (endpoint URL) a baked-in source already connects with — reused so a new
 * registration reaches the same live mock without hardcoding a port the e2e harness may reassign. */
export async function existingSourcePath(page: Page, sourceId: string): Promise<string> {
  const res = await page.request.post("/admin/graphql", {
    data: { query: "{ sources { id path } }" },
  });
  expect(res.ok(), await res.text()).toBeTruthy();
  const sources = (await res.json()).data.sources as { id: string; path: string | null }[];
  const found = sources.find((s) => s.id === sourceId);
  expect(found?.path, `source ${sourceId} has no path`).toBeTruthy();
  return found!.path!;
}

/** SQL-plane names of every table a source has registered, regardless of whether they were added
 * through the Register Table form or auto-registered by the source itself (graphql_remote). */
export async function registeredTableNames(page: Page, sourceId: string): Promise<string[]> {
  const res = await page.request.post("/admin/graphql", {
    data: { query: "{ tables { sourceId tableName } }" },
  });
  expect(res.ok(), await res.text()).toBeTruthy();
  const tables = (await res.json()).data.tables as { sourceId: string; tableName: string }[];
  return tables.filter((t) => t.sourceId === sourceId).map((t) => t.tableName);
}

/**
 * Register one of the tables a remote source offers (REQ-308, REQ-322): adding such a source
 * registers nothing, so the table is found in what the source offers and registered with the
 * columns named, each granted to org_admin, the role runSqlOnPage reads as. A named grant is used
 * as given (REQ-2154, amended 2026-11-10): "*" names no role, so a column granted ["*"] is served
 * to none and the table is in no role's schema (run 43067159378: V006 on the SQL page).
 * Returns the table's registered name.
 */
export async function registerOfferedTable(
  page: Page,
  sourceId: string,
  schemaName: string,
  nameIncludes: string,
  columns: string[],
): Promise<string> {
  expect(await registeredTableNames(page, sourceId), `${sourceId} registered tables`).toEqual([]);
  const offered = await page.request.post("/admin/graphql", {
    data: {
      query: `query($sourceId: String!, $schemaName: String!) {
        availableTables(sourceId: $sourceId, schemaName: $schemaName) { name }
      }`,
      variables: { sourceId, schemaName },
    },
  });
  expect(offered.ok(), await offered.text()).toBeTruthy();
  const offeredJson = await offered.json();
  expect(offeredJson.errors, JSON.stringify(offeredJson.errors)).toBeUndefined();
  const names = (offeredJson.data.availableTables as { name: string }[]).map((t) => t.name);
  const tableName = names.find((n) => n.includes(nameIncludes));
  expect(tableName, `${sourceId} offers no table matching ${nameIncludes}: ${names}`).toBeTruthy();
  const res = await page.request.post("/admin/graphql", {
    data: {
      query: `mutation($t: TableInput!) { registerTable(input: $t) { success message } }`,
      variables: {
        t: {
          sourceId,
          // REQ-1531: every table is registered in a domain (the demo's).
          domainId: "pet-store",
          schemaName,
          tableName,
          columns: columns.map((name) => ({ name, visibleTo: ["org_admin"] })),
        },
      },
    },
  });
  expect(res.ok(), await res.text()).toBeTruthy();
  const json = await res.json();
  expect(json.errors, JSON.stringify(json.errors)).toBeUndefined();
  expect(json.data.registerTable.success, json.data.registerTable.message).toBeTruthy();
  expect(await registeredTableNames(page, sourceId)).toEqual([tableName]);
  await expectRegisteredLive(page, { sourceId, tableName: tableName as string });
  return tableName as string;
}

export async function typeSql(page: Page, sql: string) {
  const editor = page.locator(".cm-content").first();
  await editor.click();
  await page.keyboard.press("ControlOrMeta+a");
  await page.keyboard.press("Backspace");
  await page.keyboard.type(sql);
  // Close CodeMirror's completion popup so the run sees exactly this statement.
  await page.keyboard.press("Escape");
  await expect(editor).toHaveText(sql.replace(/\s+/g, " ").trim(), { useInnerText: true });
}

/** The handler's Retry-After for `data.source_starting`, in ms. */
const SOURCE_STARTING_RETRY_AFTER_MS = 10_000;

/** The `data.source_starting` detail of a /data/sql answer whose statement met a source still
 * preparing its catalog; undefined for any other answer. */
function sourceStarting(body: string): string | undefined {
  const parsed = JSON.parse(body) as {
    results?: { error?: { body?: { code?: string; detail?: string } } }[];
  };
  const err = parsed.results?.find((r) => r.error?.body?.code === "data.source_starting");
  return err?.error?.body?.detail;
}

/** Run the SQL on the SQL page and return the rendered result rows as arrays of cell text. */
export async function runSqlOnPage(
  page: Page,
  sql: string,
  role = "org_admin",
): Promise<string[][]> {
  await page.goto("/sql");
  await page.waitForSelector(".cm-content", { timeout: 30000 });
  const picker = page.getByTestId("sql-role");
  if ((await picker.inputValue()) !== role) {
    await picker.click();
    const option = page.getByRole("option", { name: role, exact: true });
    // A lane whose config declares no roles offers none to pick; the run then acts as the caller.
    if (await option.count()) await option.click();
    else await page.keyboard.press("Escape");
  }
  await typeSql(page, sql);
  // A statement on a source whose own server is still preparing its catalog is answered
  // `data.source_starting` (503, REQ-1824) and the page says to try again in a moment: it is run
  // again, as a user would, until the source answers. Run 40693926851: the first statement on a
  // govdata source landed while its connector was still answering the engine's first catalog
  // query, and a single run left the page on that message with no grid to wait for.
  const deadline = Date.now() + SOURCE_SERVING_BUDGET_MS;
  const answers = await answersTo(page, "/data/sql");
  try {
    for (;;) {
      const runResp = answers.next();
      await page.getByTestId("sql-run").click();
      const { ok, text } = await runResp;
      expect(ok, text).toBeTruthy();
      const starting = sourceStarting(text);
      if (starting === undefined) break;
      if (Date.now() >= deadline) {
        throw new Error(`still starting after ${SOURCE_SERVING_BUDGET_MS} ms: ${starting}`);
      }
      // The handler's own Retry-After (provisa/api/app.py _source_starting_handler).
      await page.waitForTimeout(SOURCE_STARTING_RETRY_AFTER_MS);
    }
  } finally {
    await answers.stop();
  }
  // The first query on a materialize-only source lands it first; allow for that. A statement that
  // matched nothing is answered too, with no grid: a caller polling for rows asks again. A
  // statement the page answers with an error fails here with that error, not after waiting out
  // the test for a grid that cannot come (run 43067159378: a V006 sat on the page for 120 s).
  const grid = page.getByTestId("download-csv-btn");
  const empty = page.getByTestId("sql-results-empty");
  const error = page.getByTestId("sql-results-error");
  await expect(grid.or(empty).or(error)).toBeVisible({ timeout: 120000 });
  if (await error.isVisible()) {
    throw new Error(`the SQL page answered ${sql} with an error: ${await error.innerText()}`);
  }
  if (!(await grid.isVisible())) return [];
  const rows = page.locator(".sql-results-table tbody tr");
  return rows.evaluateAll((trs) =>
    trs.map((tr) =>
      Array.from(tr.querySelectorAll("td")).map((td) => td.textContent?.trim() ?? ""),
    ),
  );
}
