// Copyright (c) 2026 Kenneth Stott
// Canary: 58ae26c5-038e-4064-b61a-216f193bad75
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277 (THE SECOND LEVEL IS A LEFT LIST): the open section's pages stand down the left side of
// the page at 768, 1280 and 1900 wide, the page beside them and nothing over the window's edge.
// Explore's list is about 64 pixels on every page and a page's own left panel stands beside it.

import { test, expect, type Page } from "./coverage";

test.describe.configure({ timeout: 300_000 });

// The bar takes a second row when what it holds arrives after the page (the Env picker, the Domains
// picker), and the list moves down with it. So the bar, the list and the page are measured in one
// read of one layout: a read for each compares the list before the second row with the bar after it.
const layout = async (page: Page) => {
  await expect(page.locator("main").first()).toBeVisible({ timeout: 90_000 });
  return page.evaluate(() => {
    const box = (selector: string) => {
      const { x, y, width, height } = document.querySelector(selector)!.getBoundingClientRect();
      return { x, y, width, height };
    };
    return { at: box(".section-nav"), bar: box(".navbar"), main: box("main") };
  });
};

for (const width of [768, 1280, 1900]) {
  test(`every section lists its pages at the left at ${width}px`, async ({ page }, info) => {
    await page.setViewportSize({ width, height: 900 });
    for (const [route, section, listWidth, picker] of [
      ["/tables", "data", 192, true],
      ["/security/roles", "security", 192, true],
      ["/context/health", "context", 192, true],
      ["/admin/overview", "admin", 192, false],
      ["/graph", "explore", 64, true],
      ["/sql", "explore", 64, true],
    ] as const) {
      await page.goto(route);
      const list = page.getByTestId("section-nav");
      await expect(list, route).toHaveAttribute("data-section", section, { timeout: 90_000 });
      // A page the Domains picker narrows is read once the picker is in the bar.
      if (picker) {
        await expect(page.getByTestId("navbar-domain-trigger"), route).toBeVisible({
          timeout: 90_000,
        });
      }
      const { at, bar, main } = await layout(page);
      expect(Math.round(at.width), route).toBe(listWidth);
      expect(Math.round(at.x), route).toBe(0);
      expect(Math.round(at.y), `${route}: under the top bar`).toBe(Math.round(bar.y + bar.height));
      expect(Math.round(main.x), `${route}: the page beside the list`).toBe(listWidth);
      if (route === "/tables") {
        // The bar's last action ends where the page under it does (REQ-2277).
        await expect(page.locator(".page").first()).toBeVisible({ timeout: 90_000 });
        const ends = await page.evaluate(() =>
          [".navbar", ".page"].map(
            (selector) => getComputedStyle(document.querySelector(selector)!).paddingInlineEnd,
          ),
        );
        expect(ends, `${route}: the bar and the page end together`).toEqual(["8px", "8px"]);
      }
      // Each name stays inside the list.
      const outside = await list.evaluate((nav) => {
        const edge = nav.getBoundingClientRect().right;
        return [...nav.querySelectorAll(".section-nav__name")]
          .filter((name) => name.getBoundingClientRect().right > edge)
          .map((name) => name.textContent);
      });
      expect(outside, route).toEqual([]);
      const overflow = await page.evaluate(
        () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
      );
      expect(overflow, `${route}: page wider than the window`).toBeLessThanOrEqual(0);
      await info.attach(`${section}${route.replaceAll("/", "_")}-${width}.png`, {
        body: await page.screenshot(),
        contentType: "image/png",
      });
    }
    // Cypher's own panel, beside the list.
    await page.goto("/graph");
    await expect(page.getByTestId("graph-sidebar-handle")).toBeVisible({ timeout: 90_000 });
    expect((await page.getByTestId("graph-sidebar-handle").boundingBox())!.x).toBeGreaterThan(64);
  });
}

test("a widened list is kept for its section across pages and a reload", async ({ page }) => {
  await page.goto("/sql");
  const list = page.getByTestId("section-nav");
  await expect(list).toHaveAttribute("data-width", "narrow", { timeout: 90_000 });
  await page.getByRole("button", { name: "Widen the list" }).click();
  await list.getByRole("link", { name: "Cypher", exact: true }).click();
  await expect(page).toHaveURL(/\/graph$/);
  await expect(list).toHaveAttribute("data-width", "full");
  await page.reload();
  await expect(list).toHaveAttribute("data-width", "full", { timeout: 90_000 });
  await page.getByRole("button", { name: "Narrow the list" }).click();
  await expect(list).toHaveAttribute("data-width", "narrow");
});
