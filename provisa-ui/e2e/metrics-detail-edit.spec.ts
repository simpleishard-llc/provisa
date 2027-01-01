// Copyright (c) 2026 Kenneth Stott
// Canary: 9d4b7e2f-1c6a-4f3e-b8d5-0a2e7c4f9b13
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.

// REQ-1323: Metrics page detail-then-edit — row click opens the read-only detail
// panel (source fact + dependent views shown); Edit/Delete live inside the panel.
// REQ-1324: the create/edit dialog composes AGG(fact.column) from the fact-sourced
// three-picker builder; a fact-derived metric prefills the pickers on edit.

import { test, expect, BACKEND_URL } from "./coverage";
import { clickHeadAction } from "./source-to-query-helpers";

const ADMIN_GQL = `${BACKEND_URL}/admin/graphql`;
// REQ-2248: deleting a table retires it and keeps its name, so a name is never registered twice;
// each run (and each retry, which loads the module afresh) registers a fact of its own.
const RUN = Date.now().toString(36);
const FACT_NAME = `e2e_pet_sales_${RUN}`;
const FACT_METRIC = `${FACT_NAME}_price_sum`;
const BUILT_METRIC = `e2e_avg_pet_price_${RUN}`;

async function gql(query: string, variables: Record<string, unknown> = {}) {
  const res = await fetch(ADMIN_GQL, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ query, variables }),
  });
  return res.json() as Promise<{ data?: Record<string, unknown>; errors?: unknown[] }>;
}

async function cleanup() {
  for (const name of [FACT_METRIC, BUILT_METRIC]) {
    await gql(`mutation D($name: String!) { deleteMetric(name: $name) { success } }`, { name });
  }
  const res = await gql(`{ tables { id tableName } }`);
  const tables = (res.data?.tables ?? []) as Array<{ id: number; tableName: string }>;
  const fact = tables.find((t) => t.tableName === FACT_NAME);
  if (fact) {
    await gql(`mutation D($id: Int!) { deleteTable(id: $id) { success } }`, { id: fact.id });
  }
}

test.beforeAll(async () => {
  const res = await gql(
    `mutation R($input: FactInput!) { registerFact(input: $input) { success message } }`,
    {
      input: {
        name: FACT_NAME,
        source: "pet_store.pets",
        domainId: "pet-store",
        grain: ["species"],
        measures: [{ column: "price", agg: "sum" }],
        dimensions: [],
        // REQ-2152: a capability never widens the role's grants, so the registering role
        // (org_admin, the acting role with no auth provider) lists the fact only when granted it.
        visibleTo: ["public", "org_admin"],
      },
    },
  );
  const result = res.data?.registerFact as { success: boolean; message: string } | undefined;
  if (!result?.success) {
    throw new Error(`registerFact failed: ${result?.message ?? JSON.stringify(res.errors)}`);
  }
  // REQ-1921: registered, the fact is live: listed and read with no further step.
  const listed = await gql(`{ tables { id tableName withdrawn } }`);
  if (listed.errors) throw new Error(`tables query failed: ${JSON.stringify(listed.errors)}`);
  const fact = (
    listed.data!.tables as Array<{ id: number; tableName: string; withdrawn: boolean }>
  ).find((t) => t.tableName === FACT_NAME);
  if (!fact) throw new Error(`registered fact ${FACT_NAME} is not listed`);
  if (fact.withdrawn) throw new Error(`registered fact ${FACT_NAME} is withdrawn`);
});

test.afterAll(cleanup);

// Demo mode auto-starts the guided tour in a fresh browser profile (App.tsx), which
// navigates away from /metrics — mark it seen before the app boots.
test.beforeEach(async ({ page }) => {
  await page.addInitScript(() => localStorage.setItem("provisa_tour_seen", "true"));
});

test("REQ-1323: row click opens detail panel with source fact; edit lives inside", async ({
  page,
}) => {
  await page.goto("/metrics");
  const row = page.getByTestId(`metrics-row-${FACT_METRIC}`);
  await expect(row).toBeVisible({ timeout: 15000 });

  // No inline edit affordance on the row — detail-then-edit only.
  await expect(page.getByTestId(`metrics-edit-${FACT_METRIC}`)).toHaveCount(0);

  await row.click();
  const detail = page.getByTestId(`metric-detail-${FACT_METRIC}`);
  await expect(detail).toBeVisible();
  await expect(detail).toContainText(FACT_NAME); // source fact provenance (REQ-1320)

  // Edit from within the detail panel swaps it for the inline form (no modal),
  // prefilled with the builder pickers parsed from the expression.
  await clickHeadAction(page.getByTestId(`metric-detail-edit-${FACT_METRIC}`));
  await expect(page.getByTestId("metric-form")).toBeVisible();
  await expect(page.getByTestId("metric-expression-input")).toHaveValue(`SUM(${FACT_NAME}.price)`);
  // MetricsPage derives factTables from the tables query, so the picker stays disabled until that
  // query lands — it returns every registered table with its columns (~200 KB). Asserting the
  // prefilled value straight away reads the still-disabled empty input.
  await expect(page.getByTestId("metric-builder-fact")).toBeEnabled({ timeout: 30000 });
  await expect(page.getByTestId("metric-builder-fact")).toHaveValue(FACT_NAME);
  await expect(page.getByTestId("metric-builder-measure")).toHaveValue("price");
  await expect(page.getByTestId("metric-builder-agg")).toHaveValue("SUM");
});

test("REQ-1319, REQ-1929: the metric's REST link runs its call, and so does the same typed by hand", async ({
  page,
}) => {
  test.setTimeout(180_000); // the docs of the whole model, rendered twice
  const COMMAND = "/meta/commands/provisa.query_metric";
  const isCall = (url: string) => new URL(url).pathname === `/data/rest${COMMAND}`;
  const answer = () => page.waitForResponse((r) => isCall(r.url()), { timeout: 90000 });
  // One row, the metric's grand total, from a request naming the metric and nothing it was not given.
  const expectTotal = async (response: Awaited<ReturnType<typeof answer>>) => {
    expect([...new URL(response.url()).searchParams]).toEqual([["metric", FACT_METRIC]]);
    expect(response.status()).toBe(200);
    const { data } = (await response.json()) as { data: Record<string, unknown>[] };
    expect(data).toHaveLength(1);
    expect(Number(Object.values(data[0])[0])).toBeGreaterThan(0);
  };

  await page.goto("/metrics");
  await page.getByTestId(`metrics-row-${FACT_METRIC}`).click({ timeout: 15000 });
  const links = page.getByTestId("metric-query-links");
  await expect(links).toBeVisible({ timeout: 30000 });
  const link = page.getByTestId("metric-query-rest");
  if (!(await link.isVisible())) await page.getByTestId("metric-query-more").click();
  const linked = answer();
  await link.click();
  await expectTotal(await linked);
  await expect(page.locator(".openapi-page[data-answered]")).toBeAttached({ timeout: 30000 });

  // The same by hand, on a docs page nothing was handed to: only the metric is typed in. The docs
  // are the selected domains', and a system domain is one the reader selects.
  await page.goto("/openapi");
  await page.getByTestId("navbar-domain-trigger").click();
  await page.locator('input[data-testid="navbar-domain-item-meta"]').check();
  await page.keyboard.press("Escape");
  const docs = page.frameLocator("iframe.openapi-frame");
  await docs.locator('.opblock-tag[data-tag="meta"]').click({ timeout: 60000 });
  const operation = docs.locator(".opblock", {
    has: page.locator(`[data-path="${COMMAND}"]`),
  });
  await operation.locator(".opblock-summary-control").click();
  await operation.locator('tr[data-param-name="metric"] input').pressSequentially(FACT_METRIC);
  const typed = answer();
  await operation.locator(".btn.execute").click();
  await expectTotal(await typed);
});

test("REQ-1324: builder composes AGG(fact.column); delete lives inside detail", async ({
  page,
}) => {
  test.setTimeout(180_000); // a save and a delete, each a rebuild of the model
  await page.goto("/metrics");
  await expect(page.getByTestId(`metrics-row-${FACT_METRIC}`)).toBeVisible({ timeout: 15000 });

  await page.getByTestId("metrics-new-button").click();
  await expect(page.getByTestId("metric-create-card")).toBeVisible();

  // Same as the edit path: the picker stays disabled until the tables query lands.
  await expect(page.getByTestId("metric-builder-fact")).toBeEnabled({ timeout: 30000 });
  await page.getByTestId("metric-builder-fact").click();
  await page.getByRole("option", { name: FACT_NAME }).click();
  await page.getByTestId("metric-builder-measure").click();
  await page.getByRole("option", { name: "price" }).click();
  await page.getByTestId("metric-builder-agg").click();
  await page.getByRole("option", { name: "AVG" }).click();
  await expect(page.getByTestId("metric-expression-input")).toHaveValue(`AVG(${FACT_NAME}.price)`);
  // REQ-1324: datatype derives from the aggregate.
  await expect(page.getByTestId("metric-datatype-input")).toHaveValue("numeric");

  await page.getByTestId("metric-name-input").fill(BUILT_METRIC);
  await page.getByTestId("metric-save-button").click();
  const newRow = page.getByTestId(`metrics-row-${BUILT_METRIC}`);
  // Saving a metric re-registers its fact and rebuilds schemas server-side; under CI load the
  // row has taken longer than 15s to appear.
  await expect(newRow).toBeVisible({ timeout: 60000 });

  // The new metric is selected and its detail is open in edit, for what the first step left
  // out; leaving the form shows the detail, whose actions are in the panel's head.
  await expect(page.getByTestId("metric-description-input")).toBeVisible();
  await page.getByTestId("metric-cancel-button").click();
  await expect(page.getByTestId(`metric-detail-${BUILT_METRIC}`)).toBeVisible();

  // Delete from within the detail panel (REQ-1323).
  await clickHeadAction(page.getByTestId(`metric-detail-delete-${BUILT_METRIC}`));
  // Assert on the confirm button: Mantine's Modal-root wrapper (which carries the
  // testid) has an empty bounding box, so Playwright reads it as hidden. The dialog is the shared
  // PanelDelete's (REQ-2198): its confirm button is the dialog's test id with -confirm.
  await expect(page.getByTestId("metric-delete-modal-confirm")).toBeVisible();
  await page.getByTestId("metric-delete-modal-confirm").click();
  // Deleting rebuilds the model before it answers, as saving does: 12s before the list was asked
  // again in run 51326300816.
  await expect(page.getByTestId(`metrics-row-${BUILT_METRIC}`)).toHaveCount(0, {
    timeout: 60000,
  });
});
