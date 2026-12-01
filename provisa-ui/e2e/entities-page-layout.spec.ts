// Copyright (c) 2026 SimpleIsHard LLC
// Canary: c51568be-b287-447d-819a-f05db08061e9
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2281, REQ-2277: Context > Entities lays its page out the way Context > Classification does:
// the same page gutter on the left and right, and the same header row (title and help at the left,
// the filter centred, the add button at the right, all on one line) at the same height. The intro and
// the list and its "No entities yet." line start on that gutter too. Measured from bounding boxes at
// 1280 and 1900 wide. The entities are the route's answer (none, the maintainer's empty state);
// Classification is the harness's own.

import { test, expect, type Page } from "./coverage";

test.describe.configure({ timeout: 180_000 });

type Box = { left: number; right: number; top: number; bottom: number; middle: number };

type Layout = {
  title: Box;
  filter: Box;
  add: Box;
  intro: Box;
  list: Box;
  firstRow: Box;
  overflow: number;
};

/** The boxes of a page's header row, intro and list, measured once its add button is drawn. */
async function measure(page: Page, route: string, addTestId: string, listSelector: string) {
  await page.goto(route);
  await expect(page.getByTestId(addTestId), route).toBeVisible({ timeout: 90_000 });
  await expect(page.locator(listSelector).first(), route).toBeVisible();
  return page.evaluate((addTestId) => {
    const box = (selector: string) => {
      const r = document.querySelector(selector)!.getBoundingClientRect();
      return {
        left: r.left,
        right: r.right,
        top: r.top,
        bottom: r.bottom,
        middle: r.top + r.height / 2,
      };
    };
    return {
      title: box(".page-header [data-testid='page-title']"),
      filter: box(".page-header .search-wrap"),
      add: box(`[data-testid='${addTestId}']`),
      intro: box(".page-header + *"),
      // The list's pane: its box, not the table's, which is as wide as its columns need.
      list: box(".split-pane"),
      // The list's first line: a row on Classification, "No entities yet." on Entities.
      firstRow: box(".split-pane tbody tr"),
      overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
    };
  }, addTestId) as Promise<Layout>;
}

for (const width of [1280, 1900]) {
  test(`Entities keeps Classification's page gutter and header row at ${width}px`, async ({
    page,
  }, testInfo) => {
    await page.route(
      (url) => url.pathname === "/admin/entities",
      (route) => route.fulfill({ json: { can_create: true, entities: [] } }),
    );
    await page.setViewportSize({ width, height: 900 });

    const cls = await measure(
      page,
      "/context/classification",
      "classification-kinds-create",
      "[data-testid='classification-kinds-list']",
    );
    await testInfo.attach(`classification-${width}.png`, {
      body: await page.screenshot({ path: testInfo.outputPath(`classification-${width}.png`) }),
      contentType: "image/png",
    });
    const ent = await measure(
      page,
      "/context/entities",
      "entities-add",
      "[data-testid='entities-table']",
    );
    await expect(page.getByTestId("entities-empty")).toHaveText("No entities yet.");
    await testInfo.attach(`entities-${width}.png`, {
      body: await page.screenshot({ path: testInfo.outputPath(`entities-${width}.png`) }),
      contentType: "image/png",
    });
    const measured = JSON.stringify({ classification: cls, entities: ent }, null, 2);
    console.log(`measurements at ${width}px: ${measured}`);
    await testInfo.attach(`measurements-${width}.json`, {
      body: measured,
      contentType: "application/json",
    });

    for (const [name, l] of [
      ["classification", cls],
      ["entities", ent],
    ] as const) {
      expect(l.overflow, `${name}: page wider than the window`).toBeLessThanOrEqual(0);
      // A gutter: nothing sits on the window's edge.
      expect(l.title.left, `${name}: title off the left edge`).toBeGreaterThan(8);
      expect(width - l.add.right, `${name}: add button off the right edge`).toBeGreaterThan(8);
      // One header row: title, filter and add button share a centre line.
      expect(
        Math.abs(l.filter.middle - l.title.middle),
        `${name}: filter on the title's line`,
      ).toBeLessThan(4);
      expect(
        Math.abs(l.add.middle - l.title.middle),
        `${name}: add on the title's line`,
      ).toBeLessThan(4);
      // The filter centred between the gutters.
      const centre = (l.title.left + l.add.right) / 2;
      expect(
        Math.abs((l.filter.left + l.filter.right) / 2 - centre),
        `${name}: filter centred`,
      ).toBeLessThan(20);
    }

    // Entities against Classification: the same gutters and the same header height.
    expect(Math.abs(ent.title.left - cls.title.left), "title left gutter").toBeLessThan(1);
    expect(Math.abs(ent.add.right - cls.add.right), "add button right gutter").toBeLessThan(1);
    expect(Math.abs(ent.title.top - cls.title.top), "title top").toBeLessThan(1);
    expect(Math.abs(ent.title.middle - cls.title.middle), "header row centre line").toBeLessThan(1);
    expect(Math.abs(ent.filter.middle - cls.filter.middle), "filter centre line").toBeLessThan(1);
    expect(Math.abs(ent.add.middle - cls.add.middle), "add centre line").toBeLessThan(1);
    expect(Math.abs(ent.intro.left - cls.intro.left), "intro left gutter").toBeLessThan(1);
    expect(Math.abs(ent.list.left - cls.list.left), "list left gutter").toBeLessThan(1);
    expect(Math.abs(ent.list.right - cls.list.right), "list right gutter").toBeLessThan(1);
    // "No entities yet." starts where Classification's first row does.
    expect(Math.abs(ent.firstRow.left - cls.firstRow.left), "empty state left gutter").toBeLessThan(
      1,
    );
  });
}
