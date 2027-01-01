// Copyright (c) 2026 Kenneth Stott
// Canary: c459164f-ac90-473a-88e0-65d7fa7adb75
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// Two displays every page shares, at 1280 and 1900 wide: a tab still loading (REQ-1430: a moving
// spinner over its message, clear of the tab bar) and who may use an agent (REQ-2365: the topmost
// roles, each opening to the roles that inherit from it).

import { test, expect } from "./coverage";

test.describe.configure({ timeout: 180_000 });

for (const width of [1280, 1900]) {
  test(`a tab still loading is drawn clear of the tab bar at ${width}px`, async ({
    page,
  }, testInfo) => {
    // Never answered: the tab stays as it is while it loads.
    await page.route(
      (url) => url.pathname === "/admin/entity-alias-review",
      () => undefined,
    );
    await page.setViewportSize({ width, height: 900 });
    await page.goto("/context/entities?tab=aliases");
    const loading = page.getByTestId("page-loading");
    await expect(loading).toContainText("Loading entities", { timeout: 90_000 });
    const tabs = await page.getByRole("tab", { name: "Alias review" }).boundingBox();
    const said = await loading.getByText("Loading entities").boundingBox();
    expect(said!.y - (tabs!.y + tabs!.height)).toBeGreaterThan(100);
    await testInfo.attach(`tab-loading-${width}.png`, {
      body: await page.screenshot(),
      contentType: "image/png",
    });
  });

  test(`an agent's roles open from the topmost at ${width}px`, async ({ page }, testInfo) => {
    await page.setViewportSize({ width, height: 900 });
    await page.goto("/commands?command=agent%3Aask_your_data");
    const roles = page.getByTestId("agent-roles");
    await expect(roles).toBeVisible({ timeout: 90_000 });
    await expect(roles).not.toContainText("meta:");
    await testInfo.attach(`agent-roles-${width}.png`, {
      body: await page.screenshot(),
      contentType: "image/png",
    });
    await roles.locator('button[aria-expanded="false"]').first().click();
    await expect(roles.locator('[data-testid*="-inherited-"]').first()).toBeVisible();
    await testInfo.attach(`agent-roles-open-${width}.png`, {
      body: await page.screenshot(),
      contentType: "image/png",
    });
  });
}
