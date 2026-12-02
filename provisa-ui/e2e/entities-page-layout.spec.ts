// Copyright (c) 2026 SimpleIsHard LLC
// Canary: c51568be-b287-447d-819a-f05db08061e9
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2281 (amended 2026-12-01), REQ-2277: Context > Entities lays its page out the way Context >
// Classification does: the same page gutter on the left and right, and the same header row (title
// and help at the left, the filter on its line) at the same height. Entities has no add button: an
// entity is made from its term on the Ontology page. Its tabs and its list and "No entities yet."
// line start on that gutter too. Measured from bounding boxes at 1280 and 1900 wide. The entities
// are the route's answer (none, the maintainer's empty state); Classification is the harness's own.

import { test, expect, type Page } from "./coverage";

test.describe.configure({ timeout: 180_000 });

type Box = { left: number; right: number; top: number; bottom: number; middle: number };

type Layout = {
  title: Box;
  filter: Box;
  add: Box | null;
  intro: Box;
  list: Box;
  firstRow: Box;
  overflow: number;
};

/** The boxes of a page's header row, intro and list, measured once ``readyTestId`` is drawn; the
 * add button's when it has one. */
async function measure(
  page: Page,
  route: string,
  readyTestId: string,
  addTestId: string | null,
  listSelector: string,
) {
  await page.goto(route);
  await expect(page.getByTestId(readyTestId), route).toBeVisible({ timeout: 90_000 });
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
      add: addTestId === null ? null : box(`[data-testid='${addTestId}']`),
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
      "entities-filter",
      null,
      "[data-testid='entities-table']",
    );
    await expect(page.getByTestId("entities-empty")).toContainText("No entities yet.");
    // No + Entity: an entity is made from its term on the Ontology page.
    await expect(page.getByTestId("entities-add")).toHaveCount(0);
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
      // One header row: title and filter share a centre line.
      expect(
        Math.abs(l.filter.middle - l.title.middle),
        `${name}: filter on the title's line`,
      ).toBeLessThan(4);
    }
    // Classification's add button sits on that line, off the right edge, the filter centred.
    const add = cls.add!;
    expect(width - add.right, "classification: add button off the right edge").toBeGreaterThan(8);
    expect(
      Math.abs(add.middle - cls.title.middle),
      "classification: add on the title's line",
    ).toBeLessThan(4);
    expect(
      Math.abs((cls.filter.left + cls.filter.right) / 2 - (cls.title.left + add.right) / 2),
      "classification: filter centred",
    ).toBeLessThan(20);

    // Entities against Classification: the same gutters and the same header height.
    expect(Math.abs(ent.title.left - cls.title.left), "title left gutter").toBeLessThan(1);
    expect(Math.abs(ent.title.top - cls.title.top), "title top").toBeLessThan(1);
    expect(Math.abs(ent.title.middle - cls.title.middle), "header row centre line").toBeLessThan(1);
    expect(Math.abs(ent.filter.middle - cls.filter.middle), "filter centre line").toBeLessThan(1);
    expect(Math.abs(ent.intro.left - cls.intro.left), "intro left gutter").toBeLessThan(1);
    expect(Math.abs(ent.list.left - cls.list.left), "list left gutter").toBeLessThan(1);
    expect(Math.abs(ent.list.right - cls.list.right), "list right gutter").toBeLessThan(1);
    // "No entities yet." starts where Classification's first row does.
    expect(Math.abs(ent.firstRow.left - cls.firstRow.left), "empty state left gutter").toBeLessThan(
      1,
    );
  });
}
