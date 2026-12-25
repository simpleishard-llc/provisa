// Copyright (c) 2026 Kenneth Stott
// Canary: 0d3f6a1e-5b7c-4e29-9a84-2f1c6e8b7d53
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277 (amended 2026-12-22, STATUS PILLS SHARE THE FILTER'S LINE): the filter and its status
// pills are one line (FilterLine), and that line stands on the header's centre whatever the width
// of the page's action row: the actions yield into their (...) menu, the line does not move. On
// Context Health the lines stand in its lists, each centred in its own list. Measured at 1280 and
// 1900; the offsets are logged for the job's report.

import { test, expect } from "./coverage";

test.describe.configure({ timeout: 240_000 });

// The glossary with the filter line and its status pills is the curation view (GlossaryTab), at
// /context/ontology; /context/glossary is the read-only book, its filter alone.
const HEADER_PAGES: string[] = [
  "/tables",
  "/sources",
  "/metrics",
  "/data-products",
  "/context/ontology",
];

for (const width of [1280, 1900]) {
  test(`the filter line stands on the header's centre at ${width}px`, async ({
    page,
  }, testInfo) => {
    await page.setViewportSize({ width, height: 900 });
    for (const route of HEADER_PAGES) {
      await page.goto(route);
      await expect(page.locator("#provisa-splash")).toHaveCount(0, { timeout: 60_000 });
      const line = page.locator('.page-header > [data-testid="filter-line"]');
      await expect(line, route).toBeVisible({ timeout: 90_000 });
      await testInfo.attach(`${route.replaceAll("/", "_")}-${width}.png`, {
        body: await page.screenshot({ fullPage: false }),
        contentType: "image/png",
      });
      const m = await page.evaluate(() => {
        const box = (el: Element | null) => {
          if (el === null) return null;
          const r = el.getBoundingClientRect();
          return r.width === 0 ? null : { left: r.left, right: r.right };
        };
        const head = document.querySelector(".page-header")!;
        const h = head.getBoundingClientRect();
        const l = box(head.querySelector(':scope > [data-testid="filter-line"]'))!;
        return {
          headCenter: h.left + h.width / 2,
          headRight: h.right,
          headOverflow: head.scrollWidth - head.clientWidth,
          line: l,
          lineCenter: (l.left + l.right) / 2,
          title: box(head.querySelector('[data-testid="page-title"]')),
          actions: box(head.querySelector(":scope > .page-actions")),
          overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
        };
      });
      console.log(
        `filter-line ${route} @${width}: offset ${(m.lineCenter - m.headCenter).toFixed(1)}px`,
        JSON.stringify(m),
      );
      expect(m.overflow, `${route}: page wider than the window`).toBeLessThanOrEqual(0);
      expect(m.headOverflow, `${route}: header content wider than the header`).toBeLessThanOrEqual(
        0,
      );
      expect(
        Math.abs(m.lineCenter - m.headCenter),
        `${route}: filter line centred on the header`,
      ).toBeLessThan(2);
      if (m.title !== null)
        expect(m.title.right, `${route}: title clear of the line`).toBeLessThanOrEqual(m.line.left);
      if (m.actions !== null) {
        expect(m.actions.left, `${route}: actions clear of the line`).toBeGreaterThanOrEqual(
          m.line.right,
        );
        expect(
          Math.abs(m.actions.right - m.headRight),
          `${route}: actions at the header's right edge`,
        ).toBeLessThan(4);
      }
    }
  });

  test(`Context Health's filter lines are centred in their lists at ${width}px`, async ({
    page,
  }, testInfo) => {
    await page.setViewportSize({ width, height: 900 });
    await page.goto("/context/health");
    await expect(page.locator("#provisa-splash")).toHaveCount(0, { timeout: 60_000 });
    const lines = page.getByTestId("context-health").getByTestId("filter-line");
    await expect(lines.first()).toBeVisible({ timeout: 90_000 });
    await testInfo.attach(`_context_health-${width}.png`, {
      body: await page.screenshot({ fullPage: false }),
      contentType: "image/png",
    });
    const all = await lines.evaluateAll((els) =>
      els
        .filter((el) => el.getBoundingClientRect().width > 0)
        .map((el) => {
          const l = el.getBoundingClientRect();
          const p = el.parentElement!.getBoundingClientRect();
          return {
            list: el.parentElement!.getAttribute("data-testid"),
            offset: l.left + l.width / 2 - (p.left + p.width / 2),
          };
        }),
    );
    console.log(`filter-line /context/health @${width}:`, JSON.stringify(all));
    expect(all.length).toBeGreaterThan(0);
    for (const { list, offset } of all)
      expect(Math.abs(offset), `${list}: filter line centred in its list`).toBeLessThan(2);
  });
}
