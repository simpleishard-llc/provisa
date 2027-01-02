// Copyright (c) 2026 Kenneth Stott
// Canary: 8270ea5c-454e-49bc-bad5-448215e6e9c6
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277 rule 13 (amended 2026-12-19): a list row shows its time relative to now, with the exact
// REQ-2180 (amended 2026-11-14, THE ASK ROW IS THE OWNER'S LIST): against the real backend, the
// owner writes a product's questions in its Ask row, a saved query is run there as the reader's
// role, and one that role may not run says so and gives no rows. Rendered at 1280 and 1900 wide.

import { writeFileSync } from "node:fs";
import type { Page } from "@playwright/test";
import { test, expect } from "./coverage";

test.describe.configure({ timeout: 240_000, mode: "serial" });

// The query the reader may not run is refused on purpose.
test.use({ allowedBrowserErrors: ["the server responded with a status of 403"] });

const PRODUCT = "pet_health";
const QUESTIONS = `/admin/data-products/${PRODUCT}/questions`;
const PETS = "SELECT name, species FROM pet_store.pets ORDER BY name LIMIT 5";
const UNREADABLE = "SELECT * FROM pet_store.payroll_not_in_this_model";

const overflow = (page: Page) =>
  page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);

async function shot(page: Page, name: string) {
  expect(await overflow(page), "page wider than the window").toBeLessThanOrEqual(0);
  const body = await page.screenshot();
  if (process.env.PROVISA_E2E_RENDER_DIR)
    writeFileSync(`${process.env.PROVISA_E2E_RENDER_DIR}/${name}.png`, body);
  await test.info().attach(`${name}.png`, { body, contentType: "image/png" });
}

/** The product's page with its Ask row, the last one, expanded. */
async function openAsk(page: Page) {
  await page.goto(`/data-products?product=${PRODUCT}`);
  const toggle = page.getByTestId(`data-product-row-ask-${PRODUCT}-toggle`);
  await expect(toggle).toBeVisible({ timeout: 90_000 });
  if ((await toggle.getAttribute("aria-expanded")) !== "true") await toggle.click();
  await expect(toggle).toHaveAttribute("aria-expanded", "true");
}

test.afterAll(async ({ request }) => {
  const cleared = await request.put(QUESTIONS, { data: { questions: [] } });
  expect(cleared.ok(), await cleared.text()).toBe(true);
});

for (const width of [1280, 1900]) {
  test(`the owner's questions are written and run in the Ask row at ${width}px`, async ({
    page,
  }) => {
    const cleared = await page.request.put(QUESTIONS, { data: { questions: [] } });
    expect(cleared.ok(), await cleared.text()).toBe(true);
    await page.setViewportSize({ width, height: 1000 });
    await openAsk(page);
    await page.getByTestId("data-product-questions-empty-action").click();
    await page.getByTestId("data-product-question-text-0").fill("Which pets do we have?");
    await page.getByTestId("data-product-question-query-0").fill(PETS);
    await page.getByTestId("data-product-question-add").click();
    await page.getByTestId("data-product-question-text-1").fill("What does the payroll say?");
    await page.getByTestId("data-product-question-query-1").fill(UNREADABLE);
    await page.getByTestId("data-product-question-add").click();
    await page.getByTestId("data-product-question-text-2").fill("Which pets need a check-up?");
    await page.getByTestId("data-product-questions-save").scrollIntoViewIfNeeded();
    await shot(page, `product-ask-edit-${width}`);
    // The save answers once the model's history holds it; the first after a boot writes all of it.
    const saved = page.waitForResponse(
      (r) => r.request().method() === "PUT" && new URL(r.url()).pathname === QUESTIONS,
      { timeout: 60_000 },
    );
    await page.getByTestId("data-product-questions-save").click();
    expect((await saved).status()).toBe(200);

    await expect(page.getByTestId("data-product-question-2")).toContainText("need a check-up");
    await expect(page.getByTestId(`data-product-row-ask-${PRODUCT}-summary`)).toHaveText(
      "3 questions",
    );

    await page.getByTestId("data-product-question-1-run").click();
    await expect(page.getByTestId("data-product-question-1-refused")).toBeVisible({
      timeout: 60_000,
    });
    await expect(page.getByTestId("data-product-question-rows")).toHaveCount(0);
    await page.getByTestId("data-product-question-2").scrollIntoViewIfNeeded();
    await shot(page, `product-ask-refused-${width}`);

    await page.getByTestId("data-product-question-0-run").click();
    const rows = page.getByTestId("data-product-question-rows");
    await expect(rows).toContainText("species", { timeout: 60_000 });
    await page.getByTestId("data-product-question-0").scrollIntoViewIfNeeded();
    await shot(page, `product-ask-${width}`);

    // Kept on the server: another visit reads them, and runs none by itself.
    await openAsk(page);
    await expect(page.getByTestId("data-product-question-0-query")).toHaveText(PETS);
    await expect(page.getByTestId("data-product-question-rows")).toHaveCount(0);
  });
}
