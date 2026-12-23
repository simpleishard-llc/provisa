// Copyright (c) 2026 Kenneth Stott
// Canary: f927755d-f1dc-4133-8e44-ca6f78958f67
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277 (amended 2026-12-21, DIALOGS BESIDE POLLY): while Polly's panel is open a dialog lays out
// in the space beside it. The SQL page's + View dialog (its Domain field was under her panel) and
// the source type picker are opened with Polly open: neither reaches under her, nothing scrolls
// sideways, the Domain select takes a click, and closing her gives the dialog the window back.

import type { Locator, Page } from "@playwright/test";
import { test, expect } from "./coverage";

test.describe.configure({ timeout: 180_000 });

const SHOTS = process.env.PROVISA_RENDER_DIR;

async function box(target: Locator) {
  const b = await target.boundingBox();
  if (b === null) throw new Error("not drawn");
  return b;
}

async function openPolly(page: Page): Promise<Locator> {
  await page.getByTestId("chat-panel-toggle").click();
  const chat = page.getByTestId("chat-panel");
  await expect(chat).toBeVisible();
  return chat;
}

/** The dialog ends left of Polly's panel, and nothing in it scrolls sideways. */
async function expectBeside(dialog: Locator, chat: Locator) {
  const { x: left, width } = await box(chat);
  // The room every dialog leaves her (a drawer meets its edge) is exactly her width.
  const room = await chat.evaluate(() =>
    getComputedStyle(document.documentElement).getPropertyValue("--polly-room"),
  );
  expect(parseFloat(room)).toBeCloseTo(width, 1);
  await expect
    .poll(async () => {
      const b = await box(dialog);
      return b.x + b.width;
    })
    .toBeLessThanOrEqual(left);
  const sideways = await dialog
    .locator("[data-modal-scroll]")
    .evaluate((el) => el.scrollWidth - el.clientWidth);
  expect(sideways, "the dialog scrolls sideways").toBeLessThanOrEqual(0);
}

for (const width of [1280, 1900]) {
  test.describe(`at ${width}px`, () => {
    test.beforeEach(async ({ page }) => {
      await page.route("**/admin/mcp/chat/status", (route) =>
        route.fulfill({ json: { configured: true, reason: "" } }),
      );
      await page.setViewportSize({ width, height: 900 });
    });

    async function shot(page: Page, name: string) {
      if (SHOTS) await page.screenshot({ path: `${SHOTS}/${name}-${width}.png` });
      await test.info().attach(`${name}-${width}.png`, {
        body: await page.screenshot(),
        contentType: "image/png",
      });
    }

    test("+ View lays out beside Polly and its Domain takes a click", async ({ page }) => {
      await page.goto("/sql");
      const editor = page.locator(".cm-content").first();
      await expect(editor).toBeVisible({ timeout: 90_000 });
      await editor.click();
      await page.keyboard.type("SELECT 1 AS id");
      const chat = await openPolly(page);
      await page.getByTestId("sql-open-view-modal").click();
      const dialog = page.getByRole("dialog").filter({ has: page.getByTestId("view-alias-input") });
      await expect(dialog).toBeVisible();
      await expectBeside(dialog, chat);

      const domain = page.getByTestId("view-domain-select");
      const field = await box(domain);
      expect(field.x + field.width).toBeLessThanOrEqual((await box(chat)).x);
      await domain.click();
      await page.getByRole("option").first().click();
      await expect(domain).not.toHaveValue("");
      await shot(page, "view-polly-open");

      const beside = (await box(dialog)).width;
      await page.getByTestId("chat-panel-close").click();
      await expect(chat).toHaveCount(0);
      await expect.poll(async () => (await box(dialog)).width).toBeGreaterThan(beside);
      await shot(page, "view-polly-closed");
    });

    test("the source type picker lays out beside Polly", async ({ page }) => {
      await page.goto("/sources");
      const add = page.getByTestId("sources-add-toggle");
      await expect(add).toBeVisible({ timeout: 90_000 });
      const chat = await openPolly(page);
      await add.click();
      const dialog = page
        .getByRole("dialog")
        .filter({ has: page.getByTestId("source-type-picker-search") });
      await expect(dialog).toBeVisible();
      await expectBeside(dialog, chat);
      const background = await chat.evaluate((el) => getComputedStyle(el).backgroundColor);
      expect(background, "Polly's panel is opaque").toMatch(/^rgb\(/);
      await shot(page, "picker-polly-open");

      // Dragged to her widest, she still covers none of it, and it wraps to the space left.
      const before = (await box(chat)).width;
      await page.getByTestId("chat-panel-resize-handle").focus();
      for (let i = 0; i < 20; i += 1) await page.keyboard.press("ArrowLeft");
      await expect.poll(async () => (await box(chat)).width).toBeGreaterThan(before);
      await expectBeside(dialog, chat);
      await shot(page, "picker-polly-widest");

      await page.getByTestId("chat-panel-close").click();
      await expect(chat).toHaveCount(0);
      await shot(page, "picker-polly-closed");
    });
  });
}
