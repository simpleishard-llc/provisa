// Copyright (c) 2026 SimpleIsHard LLC
// Canary: 66469014-c566-46bf-a9c5-966fcf67ed21
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2259: a count on Context Health's cards never shrinks, wraps or is clipped -- measured in the
// browser on cards 220 px wide, holding long unbroken names, with counts of one, two and five
// digits -- and with Polly open beside the page at 1280 and 1900.

import { test, expect } from "./coverage";
import { answerHealthReads, cardsAt, COUNTS, cutCounts } from "./healthCounts";

test.describe.configure({ timeout: 180_000 });

test.beforeEach(async ({ page }) => {
  await answerHealthReads(page);
  await page.route("**/admin/mcp/chat/status", (route) =>
    route.fulfill({ json: { configured: true, reason: "" } }),
  );
});

test("every count is drawn whole on a card 220 px wide", async ({ page }) => {
  await page.goto("/context/health");
  for (const id of COUNTS) await expect(page.getByTestId(id)).toBeVisible({ timeout: 90_000 });
  await cardsAt(page, 220);
  for (const value of [1, 17, 12345])
    expect(await cutCounts(page, value), `counts of ${value}`).toEqual([]);
});

for (const width of [1280, 1900]) {
  test(`every count is drawn whole at ${width}px, Polly closed and open`, async ({
    page,
  }, testInfo) => {
    await page.setViewportSize({ width, height: 900 });
    await page.goto("/context/health");
    for (const id of COUNTS) await expect(page.getByTestId(id)).toBeVisible({ timeout: 90_000 });
    const check = async (polly: string) => {
      await testInfo.attach(`health-counts-${width}-polly-${polly}.png`, {
        body: await page.getByTestId("health-relationships").screenshot(),
        contentType: "image/png",
      });
      expect(await cutCounts(page, 12345), `Polly ${polly}`).toEqual([]);
    };
    await check("closed");
    await page.getByTestId("chat-panel-toggle").click();
    await expect(page.getByTestId("chat-panel")).toBeVisible();
    await check("open");
  });
}
