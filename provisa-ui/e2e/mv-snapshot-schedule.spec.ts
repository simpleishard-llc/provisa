// Copyright (c) 2026 Kenneth Stott
// Canary: 3a2e90c4-95f2-42f0-980d-367dd777ce49
// Canary: placeholder
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.

import { test, expect } from "./coverage";
import { withBody } from "./response-body";
import { openListRowDetail, clickHeadAction, headActionOffered } from "./source-to-query-helpers";

// REQ-962/1166/1169: an operator can create a snapshot-boundary calendar and bind it (with a grain)
// to a materialized view from the Tables admin surface — the periodic-snapshot config round-trip.
// Create calendar -> pick it -> choose grain + lateness -> save -> re-open and assert it persisted.
// Uses the pre-seeded `dim_pet` view (source_id: __derived__, materialize: true) which has viewSql
// set — source tables without viewSql do not expose the MV snapshot schedule panel.
test("create a calendar and configure an MV snapshot schedule", async ({ page }) => {
  // A schema-version advance (file-connector / sharepoint tests registering tables) makes
  // apolloClient.ts re-fetch every active query, so "Loading tables..." can reappear for up to
  // 15s mid-test. All per-step timeouts are increased to survive that.
  //
  // Two saves, and each one blocks on a full MV rebuild server-side (updateTable awaits
  // _rebuild_schemas() and activate_view_mv()). Locally the whole test costs ~35s of waiting;
  // on the 2-core CI runner with four workers it exhausted a 120s budget with the second save
  // still in flight, and the failure was reported against the line-103 wait even though that
  // wait's own 60s had not elapsed. Nothing stalls here — the budget was simply short.
  test.setTimeout(240000);
  await page.goto("/tables");
  await page.waitForSelector(".page-header", { timeout: 30000 });
  await page.waitForFunction(() => document.querySelectorAll("tr").length > 2, {
    timeout: 30000,
  });

  const openEdit = async () => {
    const row = page.locator("tr").filter({ hasText: "dim_pet" }).first();
    // REQ-2260: a reload reopens the detail left open; its row is clicked only while closed.
    await openListRowDetail(row);
    const editBtn = page.getByTestId("table-read-view-edit").first();
    await clickHeadAction(editBtn, 15000);
    // After editBtn.click(), Apollo resetStore may briefly clear the table list;
    // wait 30s for the edit form to render after the reset. A view's materialization and its
    // snapshot schedule are on the Load and timeliness tab, shown open.
    await page.getByTestId("table-section-load").click({ timeout: 30000 });
  };

  await openEdit();

  // dim_pet is already materialized (materialize: true) — verify the MV checkbox is present
  // and checked. Mantine's Checkbox renders <input> and <label> as siblings; getByLabel resolves
  // the `for` association — label-then-descendant-input never matches.
  const matCheckbox = page.getByRole("checkbox", { name: "Materialized View" });
  await expect(matCheckbox).toBeVisible({ timeout: 5000 });
  if (!(await matCheckbox.isChecked())) await matCheckbox.check();

  // The Snapshot Schedule panel is open on the tab, with no toggle.
  await expect(page.getByTestId("mv-snapshot-panel-toggle")).toHaveCount(0);
  await expect(page.getByTestId("mv-calendar")).toBeVisible();

  // Create a new snapshot calendar through the modal.
  await page.getByTestId("mv-calendar-new").click();
  await page.getByTestId("calendar-name").fill("e2e-fiscal");
  await expect(page.getByTestId("calendar-version")).toHaveValue("v1");
  // The modal closes once the save has answered and the calendars are read again: on a busy
  // runner the save alone took 3.5-4.4 s (run 40177970935), so the 5 s wait for the modal's end
  // starts at the save's answer, not the click.
  const saved = withBody(
    page.waitForResponse(
      (r) =>
        r.url().includes("/admin/graphql") &&
        (r.request().postData() ?? "").includes("CreateCalendar"),
      { timeout: 60000 },
    ),
  );
  await page.getByTestId("calendar-create-submit").click();
  const savedBody = (await saved).json<{ data?: { createCalendar?: { success?: boolean } } }>();
  expect(savedBody.data?.createCalendar?.success, JSON.stringify(savedBody)).toBe(true);

  // On success the modal closes and the picker auto-selects the new calendar. The create is a server
  // round trip (2-4 s on the CI runner) handled on a main thread still busy with the dev server's
  // warm-up chunks, so the close gets the same budget as the test's other waits.
  await expect(page.getByTestId("calendar-name")).toHaveCount(0, { timeout: 30000 });
  // mv-calendar is a Mantine Select <input>; toContainText checks text content (empty for inputs),
  // so use toHaveValue which checks the input's value attribute.
  await expect(page.getByTestId("mv-calendar")).toHaveValue(/e2e-fiscal/, { timeout: 10000 });

  // Choose a monthly grain and an allowed-lateness.
  await page.getByTestId("mv-grain").click();
  await page.getByRole("option", { name: /Monthly/i }).click();
  await page.getByTestId("mv-allowed-lateness").fill("3600");

  await page.getByRole("button", { name: /save/i }).first().click();
  await headActionOffered(page.getByTestId("table-read-view-edit").first(), 60000);

  // Re-open: navigate away first so the row starts collapsed; clicking an already-expanded row
  // toggles it closed, hiding the edit button.
  await page.goto("/tables");
  await page.waitForSelector(".page-header", { timeout: 30000 });
  await page.waitForFunction(() => document.querySelectorAll("tr").length > 2, { timeout: 30000 });

  // Re-open and assert the snapshot schedule round-tripped.
  await openEdit();
  await expect(page.getByTestId("mv-calendar")).toHaveValue(/e2e-fiscal/);
  await expect(page.getByTestId("mv-grain")).toHaveValue(/Monthly/i);
  await expect(page.getByTestId("mv-allowed-lateness")).toHaveValue("3600");

  // Revert: clear the schedule so shared config is left as found; keep materialize=true
  // since dim_pet is originally materialized.
  // mv-calendar data-testid is on the inner <input>; the Mantine clearable "×" CloseButton is
  // inside the Input rightSection wrapper. Use `.locator('button')` (not getByRole) because
  // Mantine marks the CloseButton aria-hidden, and force:true bypasses opacity/pointer-events.
  await page
    .locator('[data-testid="mv-calendar"]')
    .locator("xpath=..")
    .locator("button")
    .first()
    .click({ force: true });
  await page.getByRole("button", { name: /save/i }).first().click();
  // Wait for save chain to complete before the test ends (avoids uncaught-browser-error on teardown).
  await headActionOffered(page.getByTestId("table-read-view-edit").first(), 60000);
});
