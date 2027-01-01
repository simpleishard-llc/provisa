// Copyright (c) 2026 Kenneth Stott
// Canary: 2cb35a03-6273-4867-b51a-e3dab403f33e
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { test, expect } from "./coverage";

/**
 * REQ-2436: Ask Polly on a query longer than its editor. Its end is scrolled out of the editor's
 * view, though CodeMirror has drawn it, and the box stood there: over the results, or off the
 * page. It stands at the editor's view instead, wherever the query is scrolled to.
 */
for (const width of [1280, 1900]) {
  test(`the inline box of a long query stands at the editor at ${width} wide`, async ({ page }) => {
    await page.setViewportSize({ width, height: 900 });
    await page.route("**/admin/mcp/chat/status", (route) =>
      route.fulfill({ json: { configured: true, reason: "" } }),
    );
    await page.goto("/sql");
    const editor = page.locator(".cm-content").first();
    await editor.click();
    await page.keyboard.press("ControlOrMeta+a");
    // Inserted as one paste is, so no bracket or completion is added to it.
    const columns = Array.from({ length: 60 }, (_, i) => `  ${i} AS c${i}`).join(",\n");
    await page.keyboard.insertText(`SELECT\n${columns}`);

    const scroller = page.locator(".cm-scroller").first();
    for (const at of ["top", "bottom"] as const) {
      await scroller.evaluate((el, to) => {
        el.scrollTop = to === "top" ? 0 : el.scrollHeight;
      }, at);
      await page.getByTestId("sql-ask-polly").click();
      const box = page.getByTestId("inline-polly");
      await expect(box).toBeInViewport({ ratio: 1 });
      const [seen, stands] = [(await scroller.boundingBox())!, (await box.boundingBox())!];
      // Under the editor's lower edge or over it, a few pixels off, never far below.
      expect(stands.y).toBeLessThanOrEqual(seen.y + seen.height + 8);
      expect(stands.y + stands.height).toBeGreaterThan(seen.y);
      await page.keyboard.press("Escape");
      await expect(box).toBeHidden();
    }
  });
}
