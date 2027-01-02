// Copyright (c) 2026 Kenneth Stott
// Canary: 5d1f0c3e-6a47-4b8e-9d25-71c0e8b4a9f6
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2239: a page's diagram opens whole, as the fit control shows it, and comes back in the view
// its reader left it in: the zoom, and the point of the diagram at the canvas's centre.
//
// The drawing is read from the cytoscape core the canvas holds (``_cyreg``), and a 3D graph's
// camera from where its labels stand.

import type { Page } from "@playwright/test";
import { test, expect } from "./coverage";

test.describe.configure({ timeout: 180_000 });

/** The diagram's zoom, and the point of it at the canvas's centre. */
const viewOf = (page: Page, testId: string) =>
  page.evaluate((id) => {
    const host = document.querySelector(`[data-testid="${id}"] .pg-canvas > div`) as
      (HTMLElement & { _cyreg?: { cy: unknown } }) | null;
    if (!host?._cyreg) throw new Error(`${id}'s canvas holds no cytoscape core`);
    const cy = host._cyreg.cy as { zoom(): number; pan(): { x: number; y: number } };
    const zoom = cy.zoom();
    const pan = cy.pan();
    return {
      zoom,
      x: (host.clientWidth / 2 - pan.x) / zoom,
      y: (host.clientHeight / 2 - pan.y) / zoom,
    };
  }, testId);

/** The drawn table nearest the canvas's centre, and where it stands from that centre on screen. */
const centred = (page: Page, testId: string, named?: string) =>
  page.evaluate(
    ([id, want]) => {
      const host = document.querySelector(`[data-testid="${id}"] .pg-canvas > div`) as
        (HTMLElement & { _cyreg?: { cy: unknown } }) | null;
      if (!host?._cyreg) throw new Error(`${id}'s canvas holds no cytoscape core`);
      type Node = { id(): string; renderedPosition(): { x: number; y: number } };
      const cy = host._cyreg.cy as { nodes(sel: string): { map<T>(f: (n: Node) => T): T[] } };
      const all = cy.nodes(".pg-node:visible").map((n) => {
        const at = n.renderedPosition();
        return { id: n.id(), x: at.x - host.clientWidth / 2, y: at.y - host.clientHeight / 2 };
      });
      const near = all.sort((a, b) => Math.hypot(a.x, a.y) - Math.hypot(b.x, b.y));
      const found = want === undefined ? near[0] : near.find((n) => n.id === want);
      if (found === undefined) throw new Error(`no table ${want ?? ""} is drawn`);
      return found;
    },
    [testId, named] as const,
  );

/** Where the 3D graph's labels stand, once they stand still. */
async function labelsAt(page: Page): Promise<string[]> {
  const read = () =>
    page
      .locator('[data-testid="ontology-stage"] .p3d-labels > div')
      .evaluateAll((els) => els.map((e) => (e as HTMLElement).style.transform));
  let was = await read();
  await expect
    .poll(
      async () => {
        const now = await read();
        const still = now.length > 0 && now.join() === was.join();
        was = now;
        return still;
      },
      { intervals: [500] },
    )
    .toBe(true);
  return was;
}

const drawn = async (page: Page, testId: string) => {
  await expect(page.getByTestId(testId)).toBeVisible({ timeout: 90_000 });
  await expect(page.getByTestId(`${testId}-laying-out`)).toHaveCount(0, { timeout: 60_000 });
};

/** The 2D graph, once it draws what 2D reads: turned to from 3D it first draws what 3D had read,
 * which names no data product. */
async function lanesDrawn(page: Page) {
  await drawn(page, "ontology-lanes");
  await expect
    .poll(() =>
      page.evaluate(() => {
        const host = document.querySelector('[data-testid="ontology-lanes"] .pg-canvas > div') as
          (HTMLElement & { _cyreg?: { cy: unknown } }) | null;
        const cy = host?._cyreg?.cy as { nodes(sel: string): { length: number } } | undefined;
        return cy === undefined ? 0 : cy.nodes('[type = "product"]').length;
      }),
    )
    .toBeGreaterThan(0);
  await drawn(page, "ontology-lanes");
  return viewOf(page, "ontology-lanes");
}

/** The Ontology page; its graph view, once opened, is open when the page comes back. */
async function ontology(page: Page, first = false) {
  await page.goto("/context/ontology");
  if (first) await page.getByTestId("glossary-ontology-toggle").click({ timeout: 90_000 });
  await expect(page.getByTestId("ontology-view")).toBeVisible({ timeout: 90_000 });
}

for (const [from, to] of [
  [1900, 1280],
  [1280, 1900],
]) {
  test(`a diagram left at ${from} wide comes back to the same table at ${to}`, async ({
    page,
  }, testInfo) => {
    await page.setViewportSize({ width: from, height: 900 });
    await page.goto("/relationships?view=erd");
    await drawn(page, "erd");
    await page.getByTestId("erd-zoom-in").click();
    await page.getByTestId("erd-zoom-in").click();
    const { zoom } = await viewOf(page, "erd");
    const left = await centred(page, "erd");
    await page.locator('a[href="/"]').first().click();
    await expect(page.getByTestId("erd")).toHaveCount(0);

    await page.setViewportSize({ width: to, height: 900 });
    await page.goto("/relationships?view=erd");
    await drawn(page, "erd");
    await page.screenshot({ path: testInfo.outputPath(`back-${from}-${to}.png`) });
    expect((await viewOf(page, "erd")).zoom).toBeCloseTo(zoom, 4);
    const back = await centred(page, "erd", left.id);
    expect(Math.abs(back.x - left.x)).toBeLessThan(2);
    expect(Math.abs(back.y - left.y)).toBeLessThan(2);
  });
}

for (const width of [1280, 1900]) {
  for (const [name, url] of [
    ["Entities", "/context/entities?view=erd&erdView=tables"],
    ["Relationships", "/relationships?view=erd"],
    ["Tables", "/tables?view=erd"],
  ]) {
    test(`the ${name} diagram opens whole and comes back as it was left, at ${width}`, async ({
      page,
    }, testInfo) => {
      await page.setViewportSize({ width, height: 900 });
      await page.goto(url);
      await drawn(page, "erd");
      const opened = await viewOf(page, "erd");
      await page.screenshot({ path: testInfo.outputPath(`${name}-opened-${width}.png`) });
      await page.getByTestId("erd-fit-all").click();
      expect((await viewOf(page, "erd")).zoom).toBeCloseTo(opened.zoom, 3);

      await page.getByTestId("erd-zoom-in").click();
      await page.getByTestId("erd-zoom-in").click();
      const left = await viewOf(page, "erd");
      expect(left.zoom).toBeGreaterThan(opened.zoom);
      // Left within the page's own navigation, at once.
      await page.locator('a[href="/"]').first().click();
      await expect(page.getByTestId("erd")).toHaveCount(0);

      await page.goto(url);
      await drawn(page, "erd");
      const back = await viewOf(page, "erd");
      await page.screenshot({ path: testInfo.outputPath(`${name}-back-${width}.png`) });
      expect(back.zoom).toBeCloseTo(left.zoom, 4);
      expect(back.x).toBeCloseTo(left.x, 0);
      expect(back.y).toBeCloseTo(left.y, 0);
    });
  }

  test(`the Ontology graph comes back as it was left, in 3D and in 2D, at ${width}`, async ({
    page,
  }, testInfo) => {
    await page.setViewportSize({ width, height: 900 });
    await ontology(page, true);
    const stage = page.locator('[data-testid="ontology-stage"][data-ready]');
    await expect(stage).toBeVisible({ timeout: 60_000 });
    const opened = await labelsAt(page);
    await page.screenshot({ path: testInfo.outputPath(`ontology-3d-opened-${width}.png`) });
    await page.getByTestId("ontology-zoom-in").click();
    await expect.poll(async () => (await labelsAt(page)).join()).not.toBe(opened.join());
    const left = await labelsAt(page);
    // Longer than a view stands before it is saved.
    await page.waitForTimeout(800);
    await ontology(page);
    await expect(stage).toBeVisible({ timeout: 60_000 });
    const back = await labelsAt(page);
    await page.screenshot({ path: testInfo.outputPath(`ontology-3d-back-${width}.png`) });
    const numbers = (at: string[]) =>
      at
        .join()
        .match(/-?\d+(\.\d+)?(?=px)/g)!
        .map(Number);
    const [a, b] = [numbers(left), numbers(back)];
    expect(b.length).toBe(a.length);
    a.forEach((v, i) => expect(Math.abs(v - b[i])).toBeLessThan(3));

    await page.getByTestId("ontology-dimension").getByText("2D", { exact: true }).click();
    const flat = await lanesDrawn(page);
    await page.screenshot({ path: testInfo.outputPath(`ontology-2d-opened-${width}.png`) });
    await page.getByTestId("ontology-lanes-zoom-out").click();
    const flatLeft = await viewOf(page, "ontology-lanes");
    expect(flatLeft.zoom).toBeLessThan(flat.zoom);
    await page.waitForTimeout(800);
    await ontology(page);
    const flatBack = await lanesDrawn(page);
    expect(flatBack.zoom).toBeCloseTo(flatLeft.zoom, 4);
    expect(flatBack.x).toBeCloseTo(flatLeft.x, 0);
    expect(flatBack.y).toBeCloseTo(flatLeft.y, 0);
  });
}
