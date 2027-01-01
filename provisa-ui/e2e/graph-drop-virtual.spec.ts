// Copyright (c) 2026 Kenneth Stott
// Canary: c5a90e37-2f6b-4d18-9e74-b83d1f60a2c7
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import type { Page } from "@playwright/test";
import { test, expect } from "./coverage";

/**
 * REQ-1586, REQ-2135, REQ-2168: a pill dropped on a result whose query writes its labels without
 * their domains and makes virtual relationships joins it, and those relationships stay drawn. The
 * maintainer's case (2026-12-25): AnimalBreeds onto the pets CARED_FOR_BY the employees. A result
 * of virtual nodes alone says why nothing joins it.
 */

const CARED =
  "MATCH (p:Pets)-[:BREED_INFO]->()-[:BREED_ASSIGNMENTS]->()-[:ASSIGNMENT_EMPLOYEE]->(e:Employees) " +
  "RETURN p, e, apoc.create.vRelationship(p, 'CARED_FOR_BY', {}, e)";
const MADE = "RETURN apoc.create.vNode(['Animal'], {name: 'Rex'}) AS n";
const BREEDS = "Shelter:AnimalBreeds";

type Element = { data: (key: string) => unknown };
type Box = { x1: number; y1: number; x2: number; y2: number };
type CyInstance = {
  nodes: () => Element[];
  edges: () => Element[];
  elements: () => { renderedBoundingBox: (options: object) => Box };
  width: () => number;
  height: () => number;
};

async function run(page: Page, query: string) {
  await page.goto("/graph");
  const collapsed = page.locator(".gf-header-query-collapsed").first();
  await expect(page.locator(".gf-header-query-collapsed, .cm-content").first()).toBeVisible({
    timeout: 90_000,
  });
  if (await collapsed.isVisible()) await collapsed.click();
  const editor = page.locator(".cm-content").first();
  await expect(async () => {
    await editor.click();
    await page.keyboard.press("ControlOrMeta+a");
    await page.keyboard.insertText(query);
    expect((await editor.innerText()).replace(/\s+/g, " ").trim()).toBe(query);
  }).toPass({ timeout: 30_000 });
  await page.keyboard.press("Enter");
}

/** The types of the drawn relationships, and the labels of the drawn nodes, each with its count. */
const drawn = (page: Page) =>
  page.evaluate(() => {
    const cy = (window as unknown as Record<string, unknown>).__cy as CyInstance | undefined;
    const counts: Record<string, number> = {};
    const add = (key: unknown) => (counts[String(key)] = (counts[String(key)] ?? 0) + 1);
    cy?.nodes().forEach((n) => add((n.data("_node") as { label: string } | undefined)?.label));
    cy?.edges().forEach((e) => add((e.data("_edge") as { type: string } | undefined)?.type));
    return counts;
  });

/** Once the layout has ended: the whole drawing stands within its canvas, and has stopped moving. */
async function settled(page: Page) {
  let last = "";
  await expect(async () => {
    const box = await page.evaluate(() => {
      const cy = (window as unknown as Record<string, unknown>).__cy as CyInstance;
      const { x1, y1, x2, y2 } = cy.elements().renderedBoundingBox({ includeLabels: false });
      const within = x1 >= 0 && y1 >= 0 && x2 <= cy.width() && y2 <= cy.height();
      return { within, at: [x1, y1, x2, y2].map(Math.round).join() };
    });
    const still = box.at === last;
    last = box.at;
    expect({ ...box, still }).toMatchObject({ within: true, still: true });
  }).toPass({ timeout: 30_000, intervals: [500] });
}

for (const width of [1280, 1900]) {
  test.describe(`at ${width}px`, () => {
    test.use({ viewport: { width, height: 900 } });

    test("a pill joins a collapsed path, its virtual edges kept", async ({ page }, testInfo) => {
      test.setTimeout(240_000);
      await run(page, CARED);
      await expect
        .poll(async () => (await drawn(page)).CARED_FOR_BY ?? 0, { timeout: 90_000 })
        .toBeGreaterThan(0);
      const before = await drawn(page);
      expect(before[BREEDS]).toBeUndefined();

      const answered = page.waitForResponse(
        (r) =>
          new URL(r.url()).pathname === "/data/cypher" &&
          (r.request().postData() ?? "").includes("OPTIONAL MATCH"),
        { timeout: 90_000 },
      );
      await page.getByTestId(`graph-label-${BREEDS}`).dragTo(page.locator(".gf-frame").first());
      const response = await answered;
      expect(response.status(), response.request().postData() ?? "").toBe(200);

      await expect
        .poll(async () => (await drawn(page))[BREEDS] ?? 0, { timeout: 90_000 })
        .toBeGreaterThan(0);
      const after = await drawn(page);
      expect(after.CARED_FOR_BY).toBe(before.CARED_FOR_BY);
      expect(after.BREED_INFO).toBeGreaterThan(0);
      expect(after["Shelter:Assignments"]).toBeUndefined();
      await expect(page.getByTestId("graph-frame-drop-notice")).not.toContainText(
        "Nothing was added",
      );
      await settled(page);
      await testInfo.attach(`drop-virtual-${width}.png`, {
        body: await page.screenshot(),
        contentType: "image/png",
      });
    });

    test("a result of virtual nodes says nothing joins it", async ({ page }, testInfo) => {
      test.setTimeout(240_000);
      await run(page, MADE);
      await expect.poll(async () => (await drawn(page)).Animal, { timeout: 90_000 }).toBe(1);
      await page.getByTestId(`graph-label-${BREEDS}`).dragTo(page.locator(".gf-frame").first());
      await expect(page.getByTestId("graph-frame-drop-notice")).toHaveText(
        "A virtual node has no relationships in the model: the query made it, and it is stored " +
          "nowhere. Nothing was added.",
      );
      expect((await drawn(page)).Animal).toBe(1);
      await testInfo.attach(`drop-all-virtual-${width}.png`, {
        body: await page.screenshot(),
        contentType: "image/png",
      });
    });
  });
}
