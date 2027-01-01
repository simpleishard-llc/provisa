// Copyright (c) 2026 Kenneth Stott
// Canary: 9f41c7d2-58ab-4e06-b3c9-1d7e60a2f584
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { test, expect } from "./coverage";

/**
 * REQ-2168 (amended 2026-12-25): on the Graph page, a path collapsed to one virtual relationship
 * is drawn between its ends as any other, and its detail says it is virtual.
 */

type Point = { x: number; y: number };
type CyEdge = {
  data: (key: string) => unknown;
  renderedMidpoint: () => Point;
};
type CyInstance = {
  nodes: () => { length: number };
  edges: () => { length: number; toArray: () => CyEdge[] };
  container: () => HTMLElement;
};

const QUERY =
  "MATCH (p:PetStore:Pets)-[:BREED_INFO]->(b:Shelter:AnimalBreeds)" +
  "-[:BREED_ASSIGNMENTS]->(a:Shelter:Assignments)-[:ASSIGNMENT_EMPLOYEE]->(e:Shelter:Employees) " +
  "RETURN p, e, apoc.create.vRelationship(p, 'CARED_FOR_BY', {duty: 'care'}, e) AS r LIMIT 1";

for (const width of [1280, 1900]) {
  test.describe(`at ${width}px`, () => {
    test.use({ viewport: { width, height: 900 } });

    test("a virtual edge is drawn, and its detail says virtual", async ({ page }, testInfo) => {
      test.setTimeout(180_000);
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
        await page.keyboard.insertText(QUERY);
        expect((await editor.innerText()).replace(/\s+/g, " ").trim()).toBe(QUERY);
      }).toPass({ timeout: 30_000 });
      await page.keyboard.press("Enter");

      await page.waitForFunction(
        () => {
          const cy = (window as unknown as Record<string, unknown>).__cy as CyInstance | undefined;
          return cy != null && cy.nodes().length === 2 && cy.edges().length === 1;
        },
        undefined,
        { timeout: 90_000 },
      );
      // The layout moves the edge until it settles, so the click is made again until it lands.
      await expect(async () => {
        const at = await page.evaluate(() => {
          const cy = (window as unknown as Record<string, unknown>).__cy as CyInstance;
          const { x, y } = cy.edges().toArray()[0].renderedMidpoint();
          const box = cy.container().getBoundingClientRect();
          return { x: box.x + x, y: box.y + y };
        });
        await page.mouse.click(at.x, at.y);
        await expect(page.getByTestId("inspector-virtual")).toBeVisible({ timeout: 2_000 });
      }).toPass({ timeout: 60_000 });
      await expect(page.getByTestId("inspector-virtual")).toHaveText(
        "Virtual: made by this query, stored nowhere",
      );
      await expect(page.getByTestId("inspector-color-trigger")).toHaveText("CARED_FOR_BY");
      await testInfo.attach(`virtual-edge-${width}.png`, {
        body: await page.screenshot(),
        contentType: "image/png",
      });
    });
  });
}
