// Copyright (c) 2026 Kenneth Stott
// Canary: d0aa31c0-43a6-4273-91eb-196a29af3439
// Canary: placeholder
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.

import { test, expect } from "./coverage";
import { openListRowDetail, clickHeadAction, headActionOffered } from "./source-to-query-helpers";

// REQ-963/966: an operator can define a materialized view and its NRT debounce
// (quiet / max_delay) from the Tables admin surface. The debounce inputs are visible
// when a view table is materialized; the values persist across a save round-trip.
// Uses the pre-seeded `dim_pet` view (source_id: __derived__, materialize: true)
// which has viewSql set — source tables without viewSql do not expose the MV toggle.
test("define a materialized view with NRT debounce config", async ({ page }) => {
  // Apollo resetStore() fires when concurrent schema-version advances are detected
  // (file-connector / sharepoint tests register tables), briefly clearing the cache
  // and showing "Loading tables..." for up to 15s. All per-step timeouts are increased.
  // Budget: two save chains at up to 120s each (see the waits below) plus form interaction.
  test.setTimeout(330000);
  await page.goto("/tables");
  await page.waitForSelector(".page-header", { timeout: 30000 });
  await page.waitForFunction(() => document.querySelectorAll("tr").length > 2, {
    timeout: 30000,
  });

  // Expand the dim_pet view row and open its edit form.
  const row = page.locator("tr").filter({ hasText: "dim_pet" }).first();
  await openListRowDetail(row);
  const editBtn = page.getByTestId("table-read-view-edit").first();
  await clickHeadAction(editBtn, 15000);
  // After editBtn.click(), Apollo resetStore may briefly clear the table list;
  // wait 30s for the edit form to render after the reset. Materialization and the NRT debounce
  // are on the Load and timeliness tab.
  await page.getByTestId("table-section-load").click({ timeout: 30000 });

  // dim_pet starts with materialize: true. The Materialized View checkbox (only visible on
  // view tables with viewSql) and the NRT debounce inputs should already be rendered (REQ-963).
  // Mantine's Checkbox renders <input> and <label> as siblings (label uses a `for` attribute
  // rather than wrapping the input), so getByLabel is required here; label-then-descendant-input
  // never matches.
  const matCheckbox = page.getByRole("checkbox", { name: "Materialized View" });
  await expect(matCheckbox).toBeVisible({ timeout: 5000 });
  const quiet = page.getByTestId("mv-debounce-quiet");
  const maxDelay = page.getByTestId("mv-debounce-max-delay");
  await expect(quiet).toBeVisible();
  await expect(maxDelay).toBeVisible();

  // Set quiet=2s, max_delay=10s (REQ-963).
  await quiet.fill("2");
  await maxDelay.fill("10");

  // Save the table config; wait for the read view's edit button to reappear — it only renders
  // once handleSaveEdit completes the full sequential mutation chain (cascade comment, REQ-966).
  const saveBtn = page.getByRole("button", { name: /save/i }).first();
  await saveBtn.click();
  // 120s: this waits out the FULL chain — the UpdateTable mutation, whose response triggers a
  // schema-version refetch of every active query, then the awaited reload() — on a 2-core CI runner
  // sharing the box with another backend. Measured there: UpdateTable alone 50-55s, reload 6s, so
  // 60s ended with the form closing as the wait ran out and the values already saved.
  await headActionOffered(editBtn, 120000);

  // Re-open the edit form and assert the debounce values round-tripped (persisted).
  // Navigate to /tables first so the row starts collapsed; clicking an already-expanded row
  // would toggle it closed, hiding the edit button.
  await page.goto("/tables");
  await page.waitForSelector(".page-header", { timeout: 30000 });
  await page.waitForFunction(() => document.querySelectorAll("tr").length > 2, { timeout: 30000 });
  const rowAgain = page.locator("tr").filter({ hasText: "dim_pet" }).first();
  // REQ-2260: the reload reopens the detail left open, so its row is not clicked again.
  await openListRowDetail(rowAgain);
  const editAgain = page.getByTestId("table-read-view-edit").first();
  await clickHeadAction(editAgain, 15000);
  // After editBtn.click(), Apollo resetStore may briefly clear the table list;
  // wait 30s for the edit form to render after the reset. Materialization and the NRT debounce
  // are on the Load and timeliness tab.
  await page.getByTestId("table-section-load").click({ timeout: 30000 });

  await expect(page.getByTestId("mv-debounce-quiet")).toHaveValue("2");
  await expect(page.getByTestId("mv-debounce-max-delay")).toHaveValue("10");

  // Revert debounce to zero so the run leaves shared config as found.
  // Keep materialize=true since dim_pet is originally materialized.
  await page.getByTestId("mv-debounce-quiet").fill("0");
  await page.getByTestId("mv-debounce-max-delay").fill("0");
  await page.getByRole("button", { name: /save/i }).first().click();
  // Wait for save chain to complete before the test ends (avoids uncaught-browser-error on
  // teardown). 120s for the same chain-latency reason as the first save above.
  await headActionOffered(page.getByTestId("table-read-view-edit").first(), 120000);
});
