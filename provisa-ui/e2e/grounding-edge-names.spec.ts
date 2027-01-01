// Copyright (c) 2026 Kenneth Stott
// Canary: 4582841c-01ac-41b8-88f6-06f88ddbb85b
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2141 (NAMED GROUNDING EDGES), against the real backend: a term made the Class of the table its
// key column is in reads class, own and ref where its groundings are listed and on its graph, at
// 1280 and 1900 wide, with nothing pushed off the window.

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

/** A term the demo binds to a column of a table it can be the Class of. */
async function classable(request: APIRequestContext): Promise<{ term: number; table: number }> {
  const terms = await read<{ id: number; ref_count: number; table_count: number }[]>(
    request,
    "/admin/glossary/terms",
  );
  const held = terms
    .filter((t) => t.ref_count > 0 && t.table_count === 0)
    .sort((a, b) => b.ref_count - a.ref_count);
  for (const { id } of held) {
    const detail = await read<{ refs: Ref[] }>(request, `/admin/glossary/terms/${id}`);
    const tables = await read<{ table_id: number; groundable: boolean }[]>(
      request,
      `/admin/glossary/terms/${id}/class-tables`,
    );
    const own = tables.find(
      (t) => t.groundable && detail.refs.some((r) => r.table_id === t.table_id),
    );
    if (own) return { term: id, table: own.table_id };
  }
  throw new Error("no term of the demo can be the Class of a table one of its columns is in");
}

const overflow = (page: Page) =>
  page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);

async function shot(page: Page, name: string) {
  if (SHOTS) await page.screenshot({ path: `${SHOTS}/${name}.png` });
}

for (const width of [1280, 1900]) {
  test(`a Class term's groundings are named in its lists and graph at ${width}`, async ({
    page,
  }) => {
    const { term, table } = await classable(page.request);
    const grounded = await page.request.post(`/admin/glossary/terms/${term}/tables`, {
      data: { table_id: table },
    });
    expect(grounded.ok(), await grounded.text()).toBe(true);
    try {
      const { refs } = await read<{ refs: Ref[] }>(page.request, `/admin/glossary/terms/${term}`);
      expect(refs.map((r) => r.edge_kind)).toContain("own");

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
      await page.waitForTimeout(3000);
      await shot(page, `lanes-${width}`);
      await page.getByTestId("graph3d-dimension").getByText("3D", { exact: true }).click();
      await expect(page.locator('[data-testid="graph3d-stage"][data-ready]')).toBeVisible({
        timeout: 60_000,
      });
      await expect(
        page
          .locator(".g3d-edge-label")
          .filter({ hasText: /^(class|own|ref)$/ })
          .first(),
      ).toBeAttached({ timeout: 60_000 });
      await shot(page, `graph-${width}`);
      expect(await overflow(page)).toBeLessThanOrEqual(0);

      await page.goto("/context/ontology");
      await expect(page.getByTestId(`glossary-grounded-to-${term}-edge`)).toBeVisible({
        timeout: 90_000,
      });
      await shot(page, `list-${width}`);
      expect(await overflow(page)).toBeLessThanOrEqual(0);
    } finally {
      const removed = await page.request.delete(`/admin/glossary/terms/${term}/tables/${table}`);
      expect(removed.ok(), await removed.text()).toBe(true);
    }
  });
}
