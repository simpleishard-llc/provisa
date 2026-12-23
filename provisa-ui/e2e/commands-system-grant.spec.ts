// Copyright (c) 2026 Kenneth Stott
// Canary: 2fa9fef0-c5bc-4a97-ba20-13c5a01b31d2
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.

// REQ-1008 (amended 2026-12-02): a system command is granted to roles through the same command
// rights as any command. On the Commands page a holder of the command-management right edits the
// roles of provisa.describe with the role picker, the definition staying read-only; the grant is
// stored and served, and Use default roles returns it to the roles it ships granted to.

import { test, expect, BACKEND_URL } from "./coverage";
import { clickHeadAction } from "./source-to-query-helpers";

const COMMAND = "provisa.describe";
/** A changed grant is served once the model is rebuilt with it: 7.6s and 12.4s in run 51326300816,
 * beside the after-answer pass of the change before it. */
const REBUILT = { timeout: 60_000 };
const GRANT = `${BACKEND_URL}/admin/actions/functions/${encodeURIComponent(COMMAND)}/grant`;

async function served(): Promise<{ visibleTo: string[]; grantOverridden: boolean }> {
  const res = await fetch(`${BACKEND_URL}/admin/actions`);
  if (!res.ok) throw new Error(`GET /admin/actions failed (${res.status})`);
  const body = (await res.json()) as {
    functions: { name: string; visibleTo: string[]; grantOverridden: boolean }[];
  };
  const fn = body.functions.find((f) => f.name === COMMAND);
  if (!fn) throw new Error(`${COMMAND} is not listed`);
  return fn;
}

test.beforeEach(async ({ page }) => {
  await page.addInitScript(() => localStorage.setItem("provisa_tour_seen", "true"));
});

// Whatever a run left behind, the next starts from the shipped grant.
test.afterAll(async () => {
  await fetch(GRANT, { method: "DELETE" });
});

test("REQ-1008: a system command's roles are edited on its panel, its definition is not", async ({
  page,
}) => {
  test.setTimeout(180_000); // three rebuilds of the model, each within REBUILT
  await fetch(GRANT, { method: "DELETE" });
  await page.goto(`/commands?command=${encodeURIComponent(COMMAND)}`);
  // REQ-2277 (amended 2026-12-18): a system domain is not in view by default, so the link to a
  // command in `meta` names it as left out of the list; bringing its domain in opens its panel.
  const outOfList = page.getByTestId("detail-out-of-list");
  await expect(outOfList).toContainText(COMMAND, { timeout: 15000 });
  await expect(outOfList).toContainText("(meta)");
  await outOfList.getByTestId("detail-out-of-list-show").click();
  const panel = page.getByTestId("commands-split-panel");
  await expect(panel.getByTestId("command-system-note")).toBeVisible({ timeout: 15000 });
  await expect(panel.getByRole("button", { name: `Edit ${COMMAND}` })).toHaveCount(0);

  await clickHeadAction(
    page.getByRole("button", {
      name: `Edit the roles ${COMMAND} is granted to`,
      includeHidden: true,
    }),
  );
  await expect(panel.getByTestId("command-grant-default")).toContainText("viewer");
  await panel.getByRole("combobox", { name: "Visible To" }).click();
  await page.getByRole("option", { name: "org_admin" }).click();
  await panel.getByTestId("command-grant-save").click();

  await expect
    .poll(async () => (await served()).visibleTo.sort(), REBUILT)
    .toEqual(["org_admin", "viewer"]);
  expect((await served()).grantOverridden).toBe(true);

  await clickHeadAction(page.getByTestId(`command-grant-reset-${COMMAND}`));
  await expect.poll(async () => (await served()).grantOverridden, REBUILT).toBe(false);
  expect((await served()).visibleTo).toEqual(["viewer"]);
});
