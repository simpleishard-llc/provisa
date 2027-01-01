// Copyright (c) 2026 Kenneth Stott
// Canary: a72fbe85-4e0e-4db6-ac06-a81a02147aaa
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2281: a merge preview names the generated views it writes again, and a pull the ones whose SQL
// from the remote is not used; each lays out at 1280 and 1900 wide, pushing nothing wider.

import type { Route } from "@playwright/test";
import { test, expect } from "./coverage";

test.describe.configure({ timeout: 180_000 });

const VIEWS = ["pet_store.pet_store_party", "sales.monthly_sales_figures_by_region"];
const REPORT = { added: 0, changed: 2, removed: 0, base: "abc1234", compared: true, conflicts: [] };
const SYNC = {
  local: "abc1234",
  remote: "abc1234",
  ahead: 0,
  behind: 0,
  diverged: false,
  unsynced: false,
};

const environment = (name: string, parent: string | null) => ({
  name,
  stage: parent === null ? "production" : "development",
  created_at: null,
  created_by: "ada",
  expires_at: null,
  expired_kept_by: {},
  protected: false,
  drifted: false,
  parent,
  data_mode: parent === null ? null : "inherit",
  mutation_handling: "refused",
  can_undo: true,
  can_redo: false,
  deployed_sha: "aaaaaaa",
  status: "ready",
  source_count: 2,
  unbound_source_count: 0,
});

/** The answer of the environments API to ``path``; null leaves the call to the server. */
function answer(path: string): unknown {
  if (path.endsWith("/environments"))
    return { environments: [environment("prod", null), environment("dev", "prod")] };
  if (path.endsWith("/-/repo-integration/sync"))
    return { remote_configured: true, branches: { prod: SYNC, dev: SYNC } };
  if (path.endsWith("/merge-preview"))
    return { report: { ...REPORT, regenerated: VIEWS }, applied: false, requires_approval: false };
  if (path.endsWith("/dev/pull"))
    return { report: { ...REPORT, kept_generated: VIEWS }, applied: true, sync: SYNC };
  return null;
}

for (const width of [1280, 1900]) {
  test(`a merge and a pull name the generated views, at ${width}px`, async ({ page }, testInfo) => {
    await page.addInitScript(() => localStorage.setItem("provisa_tour_seen", "true"));
    await page.route(/\/environments(\/|\?|$)/, async (route: Route) => {
      const request = route.request();
      const json =
        request.resourceType() === "document" ? null : answer(new URL(request.url()).pathname);
      await (json === null ? route.fallback() : route.fulfill({ json }));
    });
    // The Synthetic data tab asks for the lists of dev, which this server does not have.
    await page.route("**/admin/synthetic-datasets**", (route: Route) =>
      route.fulfill({ json: [] }),
    );
    await page.setViewportSize({ width, height: 1100 });
    await page.goto("/admin/environments");
    await page.getByTestId("env-row-dev").click({ timeout: 90_000 });

    const shown = async (name: string) => {
      await testInfo.attach(`${name}-${width}.png`, {
        body: await page.screenshot(),
        contentType: "image/png",
      });
      const over = await page.evaluate(
        () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
      );
      expect(over, "page wider than the window").toBeLessThanOrEqual(0);
    };
    await page.getByTestId("env-panel-pull-dev").click();
    const kept = page.getByTestId("env-pull-kept-generated");
    for (const view of VIEWS) await expect(kept).toContainText(view);
    await shown("pull-kept-generated");

    await page.getByTestId("env-panel-merge-dev").click();
    await page.getByTestId("env-merge-preview-run").click();
    const again = page.getByTestId("env-merge-regenerated");
    for (const view of VIEWS) await expect(again).toContainText(view);
    await shown("merge-regenerated");
    await page.unrouteAll({ behavior: "wait" });
  });
}
