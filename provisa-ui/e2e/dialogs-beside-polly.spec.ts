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

/** The SQL modeling dialog's controls, by test id. */
const MODELING_CONTROLS = [
  "sql-modeling-top-tab",
  "sql-modeling-close",
  "sql-modeling-nl-input",
  "sql-modeling-nl-strict-toggle",
  "sql-modeling-generate-sql",
  "sql-modeling-run",
  "sql-modeling-sample-mode",
  "sql-modeling-sample-size",
  "sql-modeling-role",
  "sql-modeling-extract-joins",
  "sql-modeling-tab-results",
  "sql-modeling-tab-history",
];

/** Every control is drawn whole: inside each box that would clip it (down to one that scrolls to
 *  it), its label not squeezed. */
async function expectNoneCut(dialog: Locator, controls: string[]) {
  const cutOff = () =>
    dialog.evaluate((root, ids) => {
      const cut: string[] = [];
      for (const id of ids) {
        const el = root.querySelector<HTMLElement>(`[data-testid="${id}"]`);
        if (el === null) {
          cut.push(`${id} is not drawn`);
          continue;
        }
        const b = el.getBoundingClientRect();
        let scrolls = false;
        for (let up = el.parentElement; up !== null && root.contains(up); up = up.parentElement) {
          const { overflowX, overflowY } = getComputedStyle(up);
          const u = up.getBoundingClientRect();
          scrolls ||= overflowY === "auto" || overflowY === "scroll";
          if (!scrolls && overflowY === "hidden" && (b.top < u.top - 1 || b.bottom > u.bottom + 1))
            cut.push(`${id} is ${b.top}-${b.bottom} high in ${u.top}-${u.bottom}`);
          if (overflowX === "visible") continue;
          if (b.left < u.left - 1 || b.right > u.right + 1)
            cut.push(`${id} spans ${b.left}-${b.right} in ${u.left}-${u.right}`);
        }
        for (const part of [el, ...el.querySelectorAll<HTMLElement>(".mantine-Button-label")])
          if (part.tagName !== "INPUT" && part.scrollWidth > part.clientWidth + 1)
            cut.push(`${id} needs ${part.scrollWidth} and has ${part.clientWidth}`);
        if (id === "sql-modeling-nl-input" && b.width < 120) cut.push(`${id} is ${b.width} wide`);
      }
      return cut;
    }, controls);
  await expect.poll(cutOff).toEqual([]);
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
      // The option comes from the list the Domain field opened, never from another popup.
      await expect(domain).toHaveAttribute("aria-controls", /.+/);
      const list = await domain.getAttribute("aria-controls");
      if (list === null) throw new Error("the Domain field names no list");
      await page.locator(`[id="${list}"]`).getByRole("option").first().click();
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

    test("the SQL modeling dialog cuts no control beside Polly", async ({ page }) => {
      await page.goto("/relationships?sqlModeling=open");
      const dialog = page.getByRole("dialog").filter({ has: page.getByTestId("sql-modeling-run") });
      await expect(dialog).toBeVisible({ timeout: 90_000 });
      const toggle = page.getByTestId("schema-sidebar-toggle");
      const tree = page.getByTestId("schema-sidebar-handle");
      await expectNoneCut(dialog, MODELING_CONTROLS);
      await expect(tree).toBeVisible();
      await shot(page, "modeling-polly-closed");

      const chat = await openPolly(page);
      await expectBeside(dialog, chat);
      await expectNoneCut(dialog, MODELING_CONTROLS);
      await shot(page, "modeling-polly-open");

      const before = (await box(chat)).width;
      await page.getByTestId("chat-panel-resize-handle").focus();
      for (let i = 0; i < 20; i += 1) await page.keyboard.press("ArrowLeft");
      await expect.poll(async () => (await box(chat)).width).toBeGreaterThan(before);
      await expectBeside(dialog, chat);
      await expectNoneCut(dialog, MODELING_CONTROLS);
      await shot(page, "modeling-polly-widest");

      // At 1280 she leaves too little for the schema pane: it is folded, and its control opens it.
      if (width === 1280) {
        await expect(tree).toHaveCount(0);
        await expectNoneCut(dialog, ["schema-sidebar-toggle"]);
        await toggle.click();
        await expect(tree).toBeVisible();
        await expectNoneCut(dialog, MODELING_CONTROLS);
        await shot(page, "modeling-polly-widest-schema");
        // A run widens the tabs with their counts: they wrap to more rows, and all stay in reach.
        await dialog.locator(".cm-content").click();
        await page.keyboard.type("SELECT 1 AS id");
        await page.getByTestId("sql-modeling-run").click();
        await expect(page.getByTestId("sql-results-download-csv")).toBeAttached();
        await expectNoneCut(dialog, MODELING_CONTROLS);
        await page.getByTestId("sql-modeling-tab-history").click();
        await shot(page, "modeling-polly-widest-schema-run");
        await page.getByTestId("chat-panel-close").click();
        await expect(chat).toHaveCount(0);
      }
      await expect(tree).toBeVisible();
    });
  });
}
