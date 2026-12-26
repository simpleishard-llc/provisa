// Copyright (c) 2026 Kenneth Stott
// Canary: 021fd7ad-5945-4c2e-9bc0-57f4d1c945a5
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2174 (amended 2026-12-05, PARAMETERIZED TABLES IN GRAPHS): at 1280 and 1900 wide, the
// ontology term graph, a product's graph and the Tables and Relationships ERDs each offer the
// Include parameterized tables checkbox in their control row -- beside the hop control where the
// graph has one -- unchecked by default, with nothing pushing the page wider than the window.
// (Amended 2026-12-24:) an ERD with no parameterized table has no checkbox (the unit tests); the
// demo has some, so here it is always drawn. REQ-1986, REQ-1443: the Tables list badges them, for
// all roles and for a role that reads less.

import { BACKEND_URL, test, expect, type Page } from "./coverage";

test.describe.configure({ timeout: 180_000 });

const SHOTS = process.env.PROVISA_RENDER_DIR;

async function overflow(page: Page) {
  return page.evaluate(
    () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
  );
}

async function shot(page: Page, name: string, width: number) {
  if (SHOTS) await page.screenshot({ path: `${SHOTS}/${name}-${width}.png` });
}

/** The checkbox is unchecked and shares its row with beside. */
async function besideControl(page: Page, box: string, beside: string) {
  const checkbox = page.getByTestId(box);
  await expect(checkbox).toBeVisible({ timeout: 60_000 });
  await expect(checkbox).not.toBeChecked();
  const [a, b] = [await checkbox.boundingBox(), await page.getByTestId(beside).boundingBox()];
  expect(a && b, "both controls are drawn").toBeTruthy();
  // One row: their vertical extents overlap.
  expect(Math.abs(a!.y + a!.height / 2 - (b!.y + b!.height / 2))).toBeLessThan(24);
}

interface Column {
  columnName: string;
  dataType: string | null;
  nativeFilterType: string | null;
  nativeFilterRequired: boolean | null;
}
interface Listed {
  tableName: string;
  columns: Column[];
}

const parameterized = (tables: Listed[]) =>
  tables.filter((tb) => tb.columns.some((c) => c.nativeFilterType));

test("a role that reads less is told the parameters of the tables it reads", async ({
  request,
}) => {
  const listed = async (role: string): Promise<Map<string, Listed>> => {
    const answer = await request.post(`${BACKEND_URL}/admin/graphql`, {
      headers: { "X-Provisa-Role": role },
      data: {
        query:
          "{ tables { tableName columns { columnName dataType nativeFilterType nativeFilterRequired } } }",
      },
      timeout: 60_000,
    });
    const text = await answer.text();
    expect(answer.status(), text).toBe(200);
    const body = JSON.parse(text) as { errors?: unknown; data: { tables: Listed[] } };
    expect(body.errors).toBeUndefined();
    return new Map(body.data.tables.map((tb) => [tb.tableName, tb]));
  };
  const parametersOf = (tb: Listed) => tb.columns.filter((c) => c.nativeFilterType);
  const all = await listed("org_admin");
  const less = await listed("pet_analyst");
  console.log(
    `PARAMETERIZED org_admin=${parameterized([...all.values()]).length}/${all.size} ` +
      `pet_analyst=${parameterized([...less.values()]).length}/${less.size}`,
  );
  expect(less.size).toBeLessThan(all.size);
  expect(parameterized([...less.values()]).length).toBeGreaterThan(0);
  for (const [name, tb] of less)
    expect(parametersOf(tb), name).toEqual(parametersOf(all.get(name)!));
});

for (const width of [1280, 1900]) {
  test.describe(`at ${width} wide`, () => {
    test.beforeEach(async ({ page }) => {
      await page.setViewportSize({ width, height: 900 });
    });

    test("the ontology term graph", async ({ page }) => {
      await page.goto("/context/ontology");
      await expect(page.getByTestId("glossary-search")).toBeVisible({ timeout: 90_000 });
      await page.getByTestId("glossary-ontology-toggle").click();
      await expect(page.locator('[data-testid="ontology-stage"][data-ready]')).toBeVisible({
        timeout: 60_000,
      });
      await page.getByTestId("glossary-search").fill("department");
      await page.getByTestId("glossary-search").blur();
      await besideControl(page, "ontology-include-parameterized", "ontology-depth");
      expect(await overflow(page)).toBeLessThanOrEqual(0);
      await shot(page, "ontology", width);
    });

    test("a product's graph", async ({ page }) => {
      await page.goto("/data-products?product=pet_health");
      await expect(page.getByTestId("data-product-detail-pet_health")).toBeVisible({
        timeout: 90_000,
      });
      const toggle = page.getByTestId("data-product-row-related-pet_health-toggle");
      await toggle.click();
      await expect(toggle).toHaveAttribute("aria-expanded", "true");
      await page.getByTestId("graph-panel").scrollIntoViewIfNeeded();
      await expect(page.locator('[data-testid="graph-panel-stage"][data-ready]')).toBeVisible({
        timeout: 60_000,
      });
      await besideControl(page, "graph-panel-include-parameterized", "graph-panel-depth");
      expect(await overflow(page)).toBeLessThanOrEqual(0);
      await shot(page, "product", width);
    });

    for (const [name, path] of [
      ["tables-erd", "/tables?view=erd"],
      ["relationships-erd", "/relationships?view=erd"],
    ] as const) {
      test(`the ${name}`, async ({ page }) => {
        // The parameterized tables among those the ERD reads, as the server answers this caller.
        let told: number | null = null;
        page.on("response", async (r) => {
          const asked = r.request().postData() ?? "";
          if (!asked.includes('"TableListQuery"')) return;
          const { data } = (await r.json()) as { data: { tables: Listed[] } };
          told = parameterized(data.tables).length;
        });
        await page.goto(path);
        await expect(page.getByTestId("erd")).toBeVisible({ timeout: 90_000 });
        await expect(page.getByTestId("erd-column-detail")).toBeVisible({ timeout: 60_000 });
        await expect(page.getByTestId("erd-laying-out")).toHaveCount(0, { timeout: 60_000 });
        await expect.poll(() => told, { timeout: 60_000 }).toBeGreaterThan(0);
        console.log(`ERD ${name} at ${width}: parameterized=${told}`);
        await besideControl(page, "erd-include-parameterized", "erd-column-detail");
        await expect(page.getByTestId("erd-include-parameterized")).toHaveAccessibleName(
          /\(\d+\)$/,
        );
        expect(await overflow(page)).toBeLessThanOrEqual(0);
        await shot(page, name, width);
      });
    }

    test("the Tables list", async ({ page }) => {
      await page.goto("/tables?source=tag:parameterized");
      const needs = page.locator('[data-testid^="tables-needs-params-"]');
      await expect(needs.first()).toBeVisible({ timeout: 90_000 });
      await expect(needs.first()).toHaveAttribute("title", /\w/);
      expect(await overflow(page)).toBeLessThanOrEqual(0);
      await shot(page, "tables-list", width);
      // REQ-1443 (amended 2026-12-25): the menu marks what the box holds and writes into it.
      const menu = page.getByTestId("tables-tag-filter");
      const box = page.getByTestId("filter-input");
      const choice = (name: string) => page.getByRole("menuitem", { name, exact: true });
      await menu.click();
      await expect(choice("parameterized")).toHaveAttribute("aria-current", "true");
      await shot(page, "tables-tag-menu", width);
      await choice("parameterized").click();
      await expect(box).toHaveValue("");
      await menu.click();
      await choice("Not generated").click();
      await expect(box).toHaveValue("-tag:entity_links -tag:library");
      expect(await overflow(page)).toBeLessThanOrEqual(0);
      await shot(page, "tables-not-generated", width);
    });
  });
}
