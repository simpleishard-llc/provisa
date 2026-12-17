// Copyright (c) 2026 Kenneth Stott
// Canary: 6e3b9d27-1a8f-4c54-9d02-b7f4e1c8a365
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.

// REQ-1907: an operator edits a table's Role TTL list and it persists across a reload.

import type { Page } from "@playwright/test";
import { test, expect } from "./coverage";
import { openListRowDetail, openTablesPage } from "./source-to-query-helpers";

test.beforeEach(async ({ page }) => {
  // Demo mode auto-starts the guided tour in a fresh profile, which navigates away from /tables.
  await page.addInitScript(() => localStorage.setItem("provisa_tour_seen", "true"));
});

async function openPetsEditor(page: Page) {
  await openTablesPage(page);
  const petsRow = page
    .locator("tr")
    .filter({ hasText: "pet-store-sqlite" })
    .filter({ hasText: "pets" })
    .first();
  await petsRow.waitFor({ timeout: 15000 });
  // The source cell: a click at the row's centre lands on the table cell's "Edit tags" button,
  // which opens the tag popover instead of selecting the table.
  await openListRowDetail(petsRow);
  const editBtn = page.getByTestId("table-read-view-edit").first();
  await editBtn.waitFor({ timeout: 10000 });
  await editBtn.click();
  // The load settings are on the table's "Load and timeliness" section.
  const tab = page.getByTestId("table-section-load");
  await expect(tab).toContainText("Load and timeliness");
  await tab.click();
  await page.getByTestId("role-ttl-field").waitFor({ state: "visible", timeout: 15000 });
}

// The save's own completion signal is the editor closing: the save button carries data-saving
// while the mutation runs (commit, then the schema rebuild) and the form unmounts once it ends.
// The wait is on that signal; this is only its ceiling. Measured chain (J509a, run 43039578650):
// commit 3.4 s + rebuild 11.0 s = 14.4 s for the failing save, rebuild median 6.2 s, p90 12.4 s.
// 45 s is about 3x that worst save, so a slow rebuild passes and a hung save still fails.
const SAVE_CEILING_MS = 45_000;

async function save(page: Page) {
  const saveBtn = page.getByTestId("table-edit-save");
  await saveBtn.click();
  await expect(saveBtn).toBeHidden({ timeout: SAVE_CEILING_MS });
}

test("a table's role TTL list persists after reload", async ({ page }) => {
  // Up to three saves at SAVE_CEILING_MS each, plus four editor loads.
  test.setTimeout(240_000);
  await openPetsEditor(page);
  const field = page.getByTestId("role-ttl-field");
  // An attempt cut short (a timeout before its cleanup) leaves its row on the shared demo table:
  // removed first, so the list starts empty as the assertions below need.
  const leftover = field.getByTestId("role-ttl-row");
  if ((await leftover.count()) > 0) {
    while ((await leftover.count()) > 0) {
      await leftover
        .first()
        .getByRole("button", { name: /^Remove role TTL for / })
        .click();
    }
    await save(page);
    await openPetsEditor(page);
  }
  await expect(field.getByTestId("role-ttl-row")).toHaveCount(0);

  await field.getByRole("button", { name: "Add role TTL" }).click();
  const row = field.getByTestId("role-ttl-row").first();
  const role = await row.getByRole("textbox", { name: "Role" }).inputValue();
  expect(role).not.toBe("");
  const seconds = row.getByRole("textbox", { name: "TTL (seconds)" });
  await seconds.fill("7200");
  await expect(row.getByTestId("role-ttl-effective")).toContainText("7200s");
  await save(page);

  // openPetsEditor loads /tables afresh (page.goto): the reload this test asserts.
  await openPetsEditor(page);
  const reloaded = page.getByTestId("role-ttl-field").getByTestId("role-ttl-row");
  await expect(reloaded).toHaveCount(1);
  await expect(reloaded.first().getByRole("textbox", { name: "Role" })).toHaveValue(role);
  await expect(reloaded.first().getByRole("textbox", { name: "TTL (seconds)" })).toHaveValue(
    "7200",
  );

  // Leave the shared demo table as it was.
  await reloaded
    .first()
    .getByRole("button", { name: `Remove role TTL for ${role}` })
    .click();
  await save(page);
  await openPetsEditor(page);
  await expect(page.getByTestId("role-ttl-field").getByTestId("role-ttl-row")).toHaveCount(0);
});
