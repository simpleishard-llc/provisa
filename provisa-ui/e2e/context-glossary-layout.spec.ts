// Copyright (c) 2026 Kenneth Stott
// Canary: b92acc23-d250-4f5e-8d42-20f15d96121c
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// Maintainer 2026-12-21: when the Glossary scrolls, its head stays on screen; only the term list
// scrolls. At 1280 and 1900 wide, a book long enough to scroll is jumped to the letter V, and the
// head (title and search) and the letter bar are still in the window, the document itself has not
// scrolled, and V's heading sits at the top of the term list. The book is the approved-terms
// route's answer (REQ-2259).

import { test, expect } from "./coverage";

test.describe.configure({ timeout: 180_000 });

const LETTERS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ".split("");
const terms = LETTERS.flatMap((l, li) =>
  Array.from({ length: 4 }, (_, i) => ({
    id: li * 10 + i + 1,
    name: `${l.toLowerCase()}${"abcd"[i]}term`,
    definition:
      "A definition long enough to take a line or two of the page, so the book is taller than " +
      "the window at either width.",
    domains: ["*"],
    changed_at: "2026-11-01T10:00:00Z",
  })),
);

for (const width of [1280, 1900]) {
  test(`the Glossary keeps its head on screen scrolled to V at ${width}px`, async ({
    page,
  }, testInfo) => {
    await page.route(
      (url) => url.pathname === "/admin/glossary/entries",
      (route) => route.fulfill({ json: { terms, edges: [] } }),
    );
    await page.setViewportSize({ width, height: 900 });
    await page.goto("/context/glossary");
    const root = page.getByTestId("glossary-page");
    await expect(page.getByTestId("glossary-entry-aaterm")).toBeVisible({ timeout: 90_000 });

    await page.getByTestId("glossary-letter-V").click();
    const v = page.getByTestId("glossary-section-V");
    await expect(v).toBeInViewport();
    const scroll = page.getByTestId("glossary-scroll");
    // The term list scrolled, not the document.
    await expect
      .poll(() => scroll.evaluate((e) => e.scrollTop), { message: "the term list scrolled" })
      .toBeGreaterThan(0);
    await expect
      .poll(() => v.evaluate((e) => e.getBoundingClientRect().top), {
        message: "V's heading reaches the top of the term list",
      })
      .toBeLessThan((await scroll.boundingBox())!.y + 8);
    expect(await page.evaluate(() => document.scrollingElement!.scrollTop)).toBe(0);

    const head = root.locator(":scope > .page-header");
    await expect(head).toBeInViewport({ ratio: 1 });
    await expect(page.getByTestId("glossary-search")).toBeInViewport({ ratio: 1 });
    await expect(page.getByTestId("glossary-letters")).toBeInViewport({ ratio: 1 });
    // The head sits above the term list, never under it.
    const headBox = (await head.boundingBox())!;
    expect(headBox.y + headBox.height).toBeLessThanOrEqual((await scroll.boundingBox())!.y);

    await testInfo.attach(`glossary-v-${width}.png`, {
      body: await page.screenshot({ path: testInfo.outputPath(`glossary-v-${width}.png`) }),
      contentType: "image/png",
    });
  });
}
