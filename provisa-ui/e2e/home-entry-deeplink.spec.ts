// Copyright (c) 2026 Kenneth Stott
// Canary: 5d2a8f1c-7b3e-4c90-a6d4-1e9f0b7c2a35
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.

// REQ-2277 rule 4: a deep link opened on the root path keeps its query through the landing
// redirect, so /?account=open lands on the landing page with the profile dialog open.

import { test, expect } from "./coverage";

test("/?account=open lands on the landing page with the profile dialog still open", async ({
  page,
}) => {
  await page.goto("/?account=open");
  await expect(page).toHaveURL(/\/(?!\?)[^?]+\?account=open$/);
  await expect(page.getByTestId("user-profile-modal")).toBeVisible();
});
