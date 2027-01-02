// Copyright (c) 2026 Kenneth Stott
// Canary: 4582841c-01ac-41b8-88f6-06f88ddbb85b
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2141 (NAMED GROUNDING EDGES), against the real backend: a Class term reads class, own and
// ref where its groundings are listed and on its graph, at 1280 and 1900 wide, with nothing pushed
// off the window.

import type { APIRequestContext } from "@playwright/test";
import { test, expect, type Page } from "./coverage";

test.describe.configure({ timeout: 240_000, mode: "serial" });

const SHOTS = process.env.PROVISA_RENDER_DIR;

async function read<T>(request: APIRequestContext, path: string): Promise<T> {
  const res = await request.get(path);
  if (!res.ok()) throw new Error(`GET ${path}: ${res.status()} ${await res.text()}`);
  return (await res.json()) as T;
}

type Ref = { table_id: number; column_name: string; edge_kind: string };

/** A Class term of the demo with a column of its own table and one of another, and its table. */
async function classTerm(
  request: APIRequestContext,
): Promise<{ term: number; table: number; refs: Ref[] }> {
  const terms = await read<{ id: number; ref_count: number; table_count: number }[]>(
    request,
    "/admin/glossary/terms",
  );
  for (const { id } of terms.filter((t) => t.table_count > 0 && t.ref_count > 1)) {
    const { refs } = await read<{ refs: Ref[] }>(request, `/admin/glossary/terms/${id}`);
    const kinds = new Set(refs.map((r) => r.edge_kind));
    if (!kinds.has("own") || !kinds.has("ref")) continue;
    const [table] = await read<{ table_id: number }[]>(
      request,
      `/admin/glossary/terms/${id}/tables`,
    );
    return { term: id, table: table.table_id, refs };
  }
  throw new Error("no Class term of the demo holds both an own and a ref column");
}

const overflow = (page: Page) =>
  page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);

async function shot(page: Page, name: string) {
  if (!SHOTS) return;
  await page.waitForTimeout(4000); // for the eye: the graph's layout has come to rest
  await page.screenshot({ path: `${SHOTS}/${name}.png` });
}

for (const width of [1280, 1900]) {
  test(`a Class term's groundings are named in its lists and graph at ${width}`, async ({
    page,
  }) => {
    const { term, table, refs } = await classTerm(page.request);
    await page.setViewportSize({ width, height: 900 });
    await page.goto(`/context/ontology?term=${term}`);
    for (const r of refs)
      await expect(
        page.getByTestId(`glossary-grounding-${r.table_id}-${r.column_name}`),
      ).toHaveText(r.edge_kind, { timeout: 90_000 });
    await expect(page.getByTestId(`glossary-table-edge-${table}`)).toHaveText("class");
    expect(await overflow(page)).toBeLessThanOrEqual(0);
    await page
      .getByTestId(`glossary-grounding-${refs[0].table_id}-${refs[0].column_name}`)
      .scrollIntoViewIfNeeded();
    await shot(page, `term-${width}`);

    await page.getByTestId("glossary-term-dag-snippet").scrollIntoViewIfNeeded();
    await page.getByTestId("glossary-term-dag-expand").click({ timeout: 60_000 });
    await expect(page.getByTestId("graph3d-dimension")).toBeVisible({ timeout: 60_000 });
    await shot(page, `lanes-${width}`);
    await page.getByTestId("graph3d-dimension").getByText("3D", { exact: true }).click();
    await expect(page.locator('[data-testid="graph3d-stage"][data-ready]')).toBeVisible({
      timeout: 60_000,
    });
    await expect(
      page
        .locator(".g3d-edge-label:visible")
        .filter({ hasText: /^(class|own|ref)$/ })
        .first(),
    ).toBeVisible({ timeout: 60_000 });
    await shot(page, `graph-${width}`);
    expect(await overflow(page)).toBeLessThanOrEqual(0);

    // The list names each term's grounding with no term open beside it.
    await page.goto("/context/ontology");
    await page.getByRole("button", { name: "Close the detail panel" }).click({ timeout: 90_000 });
    await expect(page.getByTestId(`glossary-grounded-to-${term}-edge`)).toBeVisible({
      timeout: 90_000,
    });
    await shot(page, `list-${width}`);
    expect(await overflow(page)).toBeLessThanOrEqual(0);
  });
}
