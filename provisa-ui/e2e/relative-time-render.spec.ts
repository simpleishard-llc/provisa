// Copyright (c) 2026 Kenneth Stott
// Canary: 8af07d3d-c080-4a8a-b026-e4f8a3a5ac35
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277 rule 13 (amended 2026-12-19): a list row shows its time relative to now, with the exact
// time on hover. Rendered on the Requests list at 1280 and 1900 wide. The requests are the route's
// answer; the page is the harness's own.

import { writeFileSync } from "node:fs";
import type { Page, Route } from "@playwright/test";
import { test, expect } from "./coverage";

test.describe.configure({ timeout: 240_000 });

const HOUR = 3_600_000;

const request = (id: number, ageMs: number) => ({
  id,
  request_type: "relationship",
  capability: "approve_relationship",
  payload: { id: `orders_invoices_${id}` },
  requested_by: "asker",
  status: "pending",
  rejection_reason: null,
  resolved_by: null,
  created_at: new Date(Date.now() - ageMs).toISOString(),
  resolved_at: null,
  approvals: [],
  required_approvals: 1,
  domains: ["sales"],
  waiting_on: ["sales"],
  can_decide: true,
  can_withdraw: false,
  approve_refusal: null,
});

const REQUESTS = [request(1, 21 * HOUR + 60_000), request(2, 3 * 24 * HOUR + 60_000)];

const answer = (page: Page) =>
  page.route(
    (url) => url.pathname.endsWith("/admin/creation-requests"),
    (route: Route) => route.fulfill({ json: REQUESTS }),
  );

const overflow = (page: Page) =>
  page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);

for (const width of [1280, 1900]) {
  test(`a Requests row shows its time relative to now at ${width}px`, async ({ page }) => {
    await answer(page);
    await page.setViewportSize({ width, height: 900 });
    await page.goto("/admin/requests");
    const first = page.getByTestId("request-submitted-1");
    await expect(first).toHaveText("21h ago", { timeout: 90_000 });
    await expect(page.getByTestId("request-submitted-2")).toHaveText("3d ago");
    await first.hover();
    const tip = page.getByRole("tooltip");
    await expect(tip).toBeVisible();
    await expect(tip).toContainText(String(new Date(REQUESTS[0].created_at).getFullYear()));
    expect(await overflow(page), "page wider than the window").toBeLessThanOrEqual(0);
    const shot = await page.screenshot();
    if (process.env.PROVISA_E2E_RENDER_DIR)
      writeFileSync(
        `${process.env.PROVISA_E2E_RENDER_DIR}/requests-relative-time-${width}.png`,
        shot,
      );
    await test
      .info()
      .attach(`requests-relative-time-${width}.png`, { body: shot, contentType: "image/png" });
  });
}
