// Copyright (c) 2026 Kenneth Stott
// Canary: cea049d6-d71e-42b4-8ffe-337fe7acc3ab
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277: every Context page, and the Admin pages that share its Tags and Classification lists,
// draws the standard header -- the filter centred on it, the actions at its right edge
// -- at 1280 and at 1900 wide, with nothing pushing the page wider than the window. The Ontology
// and Lineage are held to the same header (amended 2026-12-24), against the Tables page beside them.

import { test, expect } from "./coverage";

test.describe.configure({ timeout: 180_000 });

// ``titled``: the Admin pages keep their page title; no Data or Context page draws one (maintainer
// 2026-12-15 and 2026-12-24), their (?) at the foot of the section's list. Search and Context Health
// have no header: a form heads the one, the steward summary the other.
const PAGES: { route: string; filter: boolean; titled: boolean }[] = [
  { route: "/tables", filter: true, titled: false },
  { route: "/lineage", filter: false, titled: false },
  { route: "/context/ontology", filter: true, titled: false },
  { route: "/context/glossary", filter: true, titled: false },
  { route: "/context/metrics", filter: true, titled: false },
  { route: "/context/tags", filter: true, titled: false },
  { route: "/context/classification", filter: true, titled: false },
  { route: "/context/documents", filter: true, titled: false },
  { route: "/context/sync", filter: true, titled: false },
  { route: "/admin/tags", filter: true, titled: true },
  { route: "/admin/classification-kinds", filter: true, titled: true },
];

for (const width of [1280, 1900]) {
  test(`the Context pages draw the standard header at ${width}px`, async ({ page }, testInfo) => {
    await page.setViewportSize({ width, height: 900 });
    for (const { route, filter, titled } of PAGES) {
      await page.goto(route);
      // Behind a CapabilityGate: the header renders once the identity bootstrap resolves.
      const header = page.locator(".page-header").first();
      await expect(header, route).toBeVisible({ timeout: 90_000 });
      await expect(header.getByTestId("page-title"), route).toHaveCount(titled ? 1 : 0);
      // The page's (?) is in the title or at the foot of the section's list, never both.
      await expect(page.getByTestId("page-help"), route).toHaveCount(1);
      if (!titled)
        await expect(
          page.locator(".section-nav__foot").getByTestId("page-help"),
          route,
        ).toBeVisible();
      await testInfo.attach(`${route.replaceAll("/", "_")}-${width}.png`, {
        body: await page.screenshot({ fullPage: false }),
        contentType: "image/png",
      });
      const layout = await page.evaluate(() => {
        const head = document.querySelector(".page-header")!.getBoundingClientRect();
        const search = document.querySelector(".page-header .search-wrap");
        const actions = document.querySelector(".page-header .page-actions");
        const box = (e: Element | null) => (e === null ? null : e.getBoundingClientRect());
        const s = box(search);
        const a = box(actions);
        return {
          headCenter: head.left + head.width / 2,
          headRight: head.right,
          searchCenter: s === null ? null : s.left + s.width / 2,
          actionsRight: a === null || a.width === 0 ? null : a.right,
          overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
        };
      });
      expect(layout.overflow, `${route}: page wider than the window`).toBeLessThanOrEqual(0);
      if (filter) {
        expect(layout.searchCenter, `${route}: filter in the header`).not.toBeNull();
        expect(
          Math.abs((layout.searchCenter as number) - layout.headCenter),
          `${route}: filter centred on the header`,
        ).toBeLessThan(20);
      }
      if (layout.actionsRight !== null)
        expect(
          Math.abs(layout.actionsRight - layout.headRight),
          `${route}: actions at the header's right edge`,
        ).toBeLessThan(4);
    }
  });
}

for (const width of [1280, 1900]) {
  test(`Context Search heads itself with its form, its help in the list, at ${width}px`, async ({
    page,
  }) => {
    await page.setViewportSize({ width, height: 900 });
    await page.goto("/context/search");
    await expect(page.getByTestId("search-form")).toBeVisible({ timeout: 90_000 });
    await expect(page.locator(".page-header")).toHaveCount(0);
    await expect(page.getByTestId("page-title")).toHaveCount(0);
    await expect(page.locator(".section-nav__foot").getByTestId("page-help")).toBeVisible();
    const overflow = await page.evaluate(
      () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
    );
    expect(overflow, "page wider than the window").toBeLessThanOrEqual(0);
  });
}

for (const width of [1280, 1900]) {
  test(`Context Health starts where the other pages' headers do, at ${width}px`, async ({
    page,
  }, testInfo) => {
    await page.setViewportSize({ width, height: 900 });
    await page.goto("/tables");
    const header = page.locator(".page-header").first();
    await expect(header).toBeVisible({ timeout: 90_000 });
    const headerTop = (await header.boundingBox())!.y;
    await page.goto("/context/health");
    const summary = page.getByTestId("glossary-stewardship");
    await expect(summary).toBeVisible({ timeout: 90_000 });
    await testInfo.attach(`_context_health-${width}.png`, {
      body: await page.screenshot({ fullPage: false }),
      contentType: "image/png",
    });
    await expect(page.locator(".page-header")).toHaveCount(0);
    await expect(page.getByTestId("page-title")).toHaveCount(0);
    await expect(page.locator(".section-nav__foot").getByTestId("page-help")).toBeVisible();
    expect(Math.abs((await summary.boundingBox())!.y - headerTop)).toBeLessThan(2);
  });
}
