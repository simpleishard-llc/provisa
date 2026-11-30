// Copyright (c) 2026 Kenneth Stott
// Canary: 70a9600a-84a0-4b14-af65-1c3a4398592a
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.

// REQ-2277 rule 4 gives the viewer's profile a deep link, `?account=open`. REQ-1263 puts the
// person's personal access tokens on it. The e2e backend runs with no auth provider, so the viewer
// is the unsecured dev principal: no account, so nothing to issue a token for, and /auth/tokens
// answers 401. The dialog must not ask. The coverage fixture fails the test on that browser error.

import { test, expect } from "./coverage";

// The identity bootstrap (app boot, /setup/status, /auth/me, roles) precedes the dialog.
test.describe.configure({ timeout: 120_000 });

test("the profile dialog opens on an unsecured instance without asking for tokens", async ({
  page,
}) => {
  const tokenRequests: string[] = [];
  page.on("request", (req) => {
    if (new URL(req.url()).pathname.startsWith("/auth/tokens")) tokenRequests.push(req.url());
  });

  await page.goto("/sources?account=open");
  const dialog = page.getByTestId("user-profile-modal").getByRole("dialog");
  await expect(dialog).toBeVisible({ timeout: 60_000 });
  await expect(dialog.getByTestId("profile-tokens")).toHaveCount(0);
  // REQ-1263: no account actions for the unsecured dev principal.
  await expect(dialog.getByTestId("profile-memberships")).toHaveCount(0);
  await expect(dialog.getByTestId("profile-delete-account")).toHaveCount(0);
  await expect(dialog.getByTestId("profile-save")).toHaveCount(0);
  expect(tokenRequests).toEqual([]);
});
