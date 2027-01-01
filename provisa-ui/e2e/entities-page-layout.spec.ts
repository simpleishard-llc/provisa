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
// Classification does: the same page gutter on the left and right, and the same header row (no
// title, maintainer 2026-12-15: the filter in its middle, the help at the foot of the section's
// list) at the same height. Amended 2026-12-24: Entities has its add button, + Entity, on the header's
// line as Classification's is, with View ERD (REQ-2459) after it, as a toolbar's icons follow its named
// buttons: the last command of each page ends on the same gutter. Its tabs and its list and "No entities yet."
// line start on that gutter too. Measured from bounding boxes at 1280 and 1900 wide. The entities
// are the route's answer (none, the maintainer's empty state); Classification is the harness's own.

import { test, expect, type Page } from "./coverage";

test.describe.configure({ timeout: 180_000 });

type Box = { left: number; right: number; top: number; bottom: number; middle: number };

type Layout = {
  head: Box;
  filter: Box;
  add: Box;
  /** The header row's last command: the one that ends on the right gutter. */
  last: Box;
  intro: Box;
  list: Box;
  firstRow: Box;
  overflow: number;
};

/** The boxes of a page's header row, add button, intro and list, measured once ``readyTestId`` is
 * drawn. */
async function measure(
  page: Page,
  route: string,
  readyTestId: string,
  addTestId: string,
  lastTestId: string,
  listSelector: string,
) {
  await page.goto(route);
  await expect(page.getByTestId(readyTestId), route).toBeVisible({ timeout: 90_000 });
  await expect(page.locator(listSelector).first(), route).toBeVisible();
  return page.evaluate(
    ({ addTestId, lastTestId }) => {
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
        head: box(".page-header"),
        filter: box(".page-header .search-wrap"),
        add: box(`[data-testid='${addTestId}']`),
        last: box(`[data-testid='${lastTestId}']`),
        intro: box(".page-header + *"),
        // The list's pane: its box, not the table's, which is as wide as its columns need.
        list: box(".split-pane"),
        // The list's first line: a row on Classification, "No entities yet." on Entities.
        firstRow: box(".split-pane tbody tr"),
        overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
      };
    },
    { addTestId, lastTestId },
  ) as Promise<Layout>;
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
      "entities-add",
      "entities-erd-toggle",
      "[data-testid='entities-table']",
    );
    await expect(page.getByTestId("entities-empty")).toContainText("No entities yet.");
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
      expect(l.head.left, `${name}: header off the left edge`).toBeGreaterThan(8);
      // One header row: the filter on the header's centre line, with no title.
      expect(
        Math.abs(l.filter.middle - l.head.middle),
        `${name}: filter on the header's line`,
      ).toBeLessThan(4);
      expect(
        Math.abs((l.filter.left + l.filter.right) / 2 - (l.head.left + l.head.right) / 2),
        `${name}: filter centred`,
      ).toBeLessThan(20);
    }
    // Each add button sits on that line, off the right edge, the filter centred.
    for (const [name, l] of [
      ["classification", cls],
      ["entities", ent],
    ] as const) {
      // The page's own side margin is 8px (REQ-2277); Entities has the diagram's button after it.
      expect(width - l.add.right, `${name}: add button off the right edge`).toBeGreaterThanOrEqual(
        8,
      );
      expect(
        Math.abs(l.add.middle - l.filter.middle),
        `${name}: add on the filter's line`,
      ).toBeLessThan(4);
    }
    expect(Math.abs(ent.last.right - cls.last.right), "last command right gutter").toBeLessThan(1);
    // View ERD follows + Entity at once, on its line.
    const gap = ent.last.left - ent.add.right;
    expect(gap, "View ERD after + Entity").toBeGreaterThanOrEqual(0);
    expect(gap, "View ERD beside + Entity").toBeLessThan(16);
    expect(Math.abs(ent.last.middle - ent.add.middle), "View ERD on the line").toBeLessThan(4);

    // Entities against Classification: the same gutters and the same header height.
    expect(Math.abs(ent.head.left - cls.head.left), "header left gutter").toBeLessThan(1);
    expect(Math.abs(ent.head.top - cls.head.top), "header top").toBeLessThan(1);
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
