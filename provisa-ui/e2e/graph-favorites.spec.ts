// Copyright (c) 2026 Kenneth Stott
// Canary: edcc5ab6-8fd8-46fe-8fca-9432798b6ebf
// Canary: placeholder
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.

import { test, expect, BACKEND_URL } from "./coverage";
import type { APIRequestContext, Locator, Page } from "@playwright/test";
import { scopedStorageKey } from "./storageScope";

// REQ-779, REQ-2425: favorites are the person's own list on the server, which every test against
// one backend shares, so each test names its own and finds it by that name.
const API = `${BACKEND_URL}/admin/favorites`;
const QUERY = "MATCH (n:Inquiries) RETURN n LIMIT 5";

type Kept = { id: number; label: string; language: string | null; text: string | null };

let prefix = "";

test.beforeEach(() => {
  prefix = `e2e ${test.info().testId} ${test.info().retry} ${Date.now()}`;
});

async function kept(request: APIRequestContext): Promise<Kept[]> {
  const res = await request.get(API);
  expect(res.ok(), await res.text()).toBe(true);
  const { favorites } = (await res.json()) as { favorites: Kept[] };
  return favorites.filter((f) => f.label.startsWith(prefix));
}

test.afterEach(async ({ page }) => {
  for (const { id } of await kept(page.request)) {
    const res = await page.request.delete(`${API}/${id}`);
    expect(res.ok(), await res.text()).toBe(true);
  }
});

async function openFavorites(page: Page): Promise<void> {
  // The sidebar is inside GraphPage, and OnboardGate withholds its children until the auth
  // bootstrap (/auth/me, roles, domains) settles — so this waits on the whole shell, not a widget.
  // On a 4-worker CI runner that settles well past 15s: the passing retries of these tests measured
  // 19-27s end to end.
  const favTab = page.getByTestId("graph-sidebar-tab-favorites");
  await expect(favTab).toBeVisible({ timeout: 60000 });
  await favTab.click();
}

const itemOf = (page: Page, label: string): Locator =>
  page.locator(".graph-fav-item").filter({ has: page.getByText(label, { exact: true }) });

async function seedFavoriteAndOpenPanel(page: Page): Promise<Locator> {
  const res = await page.request.post(API, {
    data: { kind: "query", label: prefix, language: "cypher", text: QUERY },
  });
  expect(res.ok(), await res.text()).toBe(true);
  await page.goto("/graph");
  await openFavorites(page);
  const favItem = itemOf(page, prefix);
  await expect(favItem).toBeVisible();
  return favItem;
}

test("favorites panel shows label and action buttons on hover", async ({ page }) => {
  const favItem = await seedFavoriteAndOpenPanel(page);

  await expect(favItem.locator(".graph-fav-label")).toHaveText(prefix);

  // Hover to reveal action buttons
  await favItem.hover();
  await expect(favItem.locator(".graph-fav-run")).toBeVisible();
  await expect(favItem.locator(".graph-fav-rename-btn")).toBeVisible();
  await expect(favItem.locator(".graph-fav-del")).toBeVisible();
});

test("clicking favorite label loads query into editor (edit mode)", async ({ page }) => {
  const favItem = await seedFavoriteAndOpenPanel(page);

  await favItem.locator(".graph-fav-label").click();

  // Query loads into the top-bar collapsed display (not a frame editor). The display shows the
  // query as its text; the full query is its hover tip (the shared Tip), not a native title.
  const queryDisplay = page.locator(".gf-header-query-collapsed");
  await expect(queryDisplay).toBeVisible({ timeout: 5000 });
  await expect(queryDisplay).toHaveText(QUERY);
});

test("rename inline: click ✎ shows input, Enter commits on the server", async ({ page }) => {
  const favItem = await seedFavoriteAndOpenPanel(page);

  await favItem.hover();
  await favItem.locator(".graph-fav-rename-btn").click();

  // One rename is open at a time; its item no longer holds the label it was found by.
  const renameInput = page.locator(".graph-fav-rename-input");
  await expect(renameInput).toBeVisible();
  await expect(renameInput).toBeFocused();

  const renamed = `${prefix} renamed`;
  await renameInput.fill(renamed);
  await renameInput.press("Enter");

  await expect(renameInput).not.toBeVisible();
  await expect(itemOf(page, renamed)).toBeVisible();
  expect((await kept(page.request)).map((f) => f.label)).toEqual([renamed]);
});

test("delete button removes the favorite from the server", async ({ page }) => {
  const favItem = await seedFavoriteAndOpenPanel(page);

  await favItem.hover();
  await favItem.locator(".graph-fav-del").click();

  await expect(favItem).toHaveCount(0);
  expect(await kept(page.request)).toEqual([]);
});

test("the user menu's Favorites opens the query on the graph page, not run", async ({ page }) => {
  await seedFavoriteAndOpenPanel(page);
  await page.goto("/sql?favorites=open");
  const dialog = page.getByTestId("favorites");
  await expect(dialog).toBeVisible({ timeout: 60000 });
  await dialog.getByRole("button", { name: prefix, exact: true }).click();

  await expect(page).toHaveURL(/\/graph$/);
  await expect(page.locator(".gf-header-query-collapsed")).toHaveText(QUERY);
  await expect(page.locator(".gf-frame")).toHaveCount(0);
});

test("what the browser kept is copied to the server once", async ({ page }) => {
  const key = await scopedStorageKey(page.request, "provisa.graph.favorites");
  const old = ["a", "b"].map((id, i) => ({
    id: `${prefix} ${id}`,
    query: `MATCH (n:Inquiries) WHERE n.name = '${prefix} ${id}' RETURN n LIMIT 5`,
    label: `${prefix} ${id}`,
    ts: i + 1,
  }));
  // Seeded on the first load only: an init script runs again on each load.
  await page.addInitScript(
    ([k, value]) => {
      if (sessionStorage.getItem("e2e-seeded")) return;
      sessionStorage.setItem("e2e-seeded", "true");
      localStorage.setItem(k, value);
    },
    [key, JSON.stringify(old)],
  );
  await page.goto("/graph");
  await openFavorites(page);
  for (const f of old) await expect(itemOf(page, f.label)).toBeVisible();
  await expect.poll(() => page.evaluate((k) => localStorage.getItem(k), key)).toBeNull();

  await page.reload();
  await openFavorites(page);
  for (const f of old) await expect(itemOf(page, f.label)).toHaveCount(1);
  expect((await kept(page.request)).map((f) => [f.label, f.language, f.text])).toEqual(
    old.map((f) => [f.label, "cypher", f.query]),
  );
});
