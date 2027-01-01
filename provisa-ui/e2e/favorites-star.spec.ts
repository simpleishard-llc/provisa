// Copyright (c) 2026 Kenneth Stott
// Canary: 87426ad3-da59-456b-b738-1b414eb7a4cb
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2425: the star of what is in the person's favorites is filled in, and a press takes it out. A
// diagram opened from Favorites, or drawn again as it was kept, stands where it stood: its star is
// filled in on the real canvas.

import { test, expect, BACKEND_URL, type Page } from "./coverage";

const API = `${BACKEND_URL}/admin/favorites`;
type Kept = { id: number; kind: string; objectId: string | null; label: string };

const kept = async (page: Page): Promise<Kept[]> => {
  const res = await page.request.get(API);
  expect(res.ok(), await res.text()).toBe(true);
  return ((await res.json()) as { favorites: Kept[] }).favorites;
};

const ofTables = async (page: Page) =>
  (await kept(page)).filter((f) => f.kind === "diagram" && f.objectId === "tables");

const clear = async ({ page }: { page: Page }) => {
  for (const { id } of await ofTables(page)) {
    const res = await page.request.delete(`${API}/${id}`);
    expect(res.ok(), await res.text()).toBe(true);
  }
};
test.beforeEach(clear);
test.afterEach(clear);

test("a diagram's star is filled in while it stands as it was kept", async ({ page }) => {
  const star = page.getByTestId("erd-favorite");
  const says = (filled: boolean) =>
    expect(star).toHaveAttribute("data-filled", String(filled), { timeout: 60_000 });
  await page.goto("/tables?view=erd&erdFilter=pet");
  await expect(star).toBeEnabled({ timeout: 60_000 });
  // While it is laid out the diagram is not drawn, and there is nothing to keep.
  await expect(page.getByTestId("erd-laying-out")).toHaveCount(0, { timeout: 60_000 });
  await says(false);
  await star.click();
  await says(true);
  const [favorite, ...others] = await ofTables(page);
  expect(others).toEqual([]);

  await page.goto("/sql?favorites=open");
  await page.getByTestId(`favorite-open-${favorite.id}`).click({ timeout: 60_000 });
  await expect(page).toHaveURL(/\/tables\?/);
  await says(true);

  await page.goto("/tables?view=erd&erdFilter=pet");
  await says(true);
  await star.click();
  await says(false);
  expect(await ofTables(page)).toEqual([]);
});
