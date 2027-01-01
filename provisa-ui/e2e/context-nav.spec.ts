// Copyright (c) 2026 Kenneth Stott
// Canary: 3e63e1d7-0eda-46b6-8ca2-5c3c7eddede8
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.

// REQ-2259: the Context group replaces the top-level Ontology and Library links. Its pages are
// reached from the group's list at their /context/ routes, and Context Sync is no longer in Admin.

import { test, expect } from "./coverage";

test("the Context group opens the Ontology, Documents, Context Sync and Context Health pages", async ({
  page,
}) => {
  await page.goto("/");
  await expect(page.locator(".navbar-links").getByRole("link", { name: "Ontology" })).toHaveCount(
    0,
  );
  await expect(page.locator(".navbar-links").getByRole("link", { name: "Library" })).toHaveCount(0);

  await page.getByTestId("nav-group-context").click();
  const list = page.locator(".section-nav");
  await list.getByRole("link", { name: "Ontology", exact: true }).click();
  await expect(page).toHaveURL(/\/context\/ontology$/);

  await list.getByRole("link", { name: "Documents", exact: true }).click();
  await expect(page).toHaveURL(/\/context\/documents$/);
  // No page title (maintainer 2026-12-15): the Documents page is known by its filter.
  await expect(page.getByTestId("reflib-filter")).toBeVisible();

  await list.getByRole("link", { name: "Context Sync", exact: true }).click();
  await expect(page).toHaveURL(/\/context\/sync$/);
  await expect(page.getByTestId("syncing")).toBeVisible();

  // REQ-2259: Context Health is open, the group's first page.
  await list.getByRole("link", { name: "Context Health", exact: true }).click();
  await expect(page).toHaveURL(/\/context\/health$/);
  await expect(page.getByTestId("context-health")).toBeVisible();
});

test("Admin no longer lists Syncing", async ({ page }) => {
  await page.goto("/admin/overview");
  const rail = page.getByTestId("section-nav");
  await expect(rail).toBeVisible();
  await expect(rail.getByRole("link", { name: "Syncing" })).toHaveCount(0);
  // REQ-1483 (amended 2026-11-14): the tab is Migrations, not Import.
  await expect(rail.getByRole("link", { name: "Migrations", exact: true })).toBeVisible();
  await expect(rail.getByRole("link", { name: "Import" })).toHaveCount(0);
});
