// Copyright (c) 2026 Kenneth Stott
// Canary: 8f432eef-bacd-4eb6-a42e-eb33d4c7b45e
// Canary: placeholder
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { test, expect, BACKEND_URL } from "./coverage";
import { withBody } from "./response-body";

/**
 * REQ-2376 (amended 2026-12-16): a relationship type's chip names its end nodes and returns them
 * with the relationship, MATCH (a:Source)-[r:TYPE]->(b:Target) RETURN a, r, b LIMIT 25, so the
 * Cypher page draws the nodes the relationships join, not edges with no ends.
 */

const TYPE = "HAS_PETS";

type CyInstance = { nodes: () => { length: number }; edges: () => { length: number } };

for (const width of [1280, 1900]) {
  test.describe(`at ${width}px`, () => {
    test.use({ viewport: { width, height: 900 } });

    test(`the ${TYPE} chip draws its relationships with their end nodes`, async ({
      page,
      request,
    }, testInfo) => {
      test.setTimeout(180_000);
      const schema = (await (await request.get(`${BACKEND_URL}/data/graph-schema`)).json()) as {
        relationship_types: { type: string; source: string; target: string }[];
      };
      const ends = schema.relationship_types.filter((r) => r.type === TYPE);
      expect(ends.length, `the server registers ${TYPE}`).toBeGreaterThan(0);

      await page.goto("/graph");
      const chip = page.locator("button.graph-rel-badge", { hasText: new RegExp(`^${TYPE}$`) });
      const next = page.getByRole("button", { name: "Next page" }).last();
      // The relationship types are listed 50 to a page; the chip is on the page that lists it.
      await expect(page.locator("button.graph-rel-badge").first()).toBeVisible({
        timeout: 90_000,
      });
      for (let i = 0; i < 20 && !(await chip.isVisible()); i += 1) await next.click();
      await expect(chip).toBeEnabled({ timeout: 30_000 });

      const sentQuery = withBody(
        page.waitForResponse(
          (r) =>
            new URL(r.url()).pathname === "/data/cypher" &&
            r.request().method() === "POST" &&
            ((r.request().postDataJSON() as { query?: string } | null)?.query ?? "").includes(
              `[r:${TYPE}]`,
            ),
          { timeout: 90_000 },
        ),
      );
      await chip.click();
      const answered = await sentQuery;
      const query = (answered.response.request().postDataJSON() as { query: string }).query;
      const branches = query.split("\nUNION ALL\n");
      for (const branch of branches)
        expect(branch).toMatch(
          new RegExp(
            `^MATCH \\(a:[\\w:]+\\)-\\[r:${TYPE}\\]->\\(b:[\\w:]+\\) RETURN a, r, b LIMIT 25$`,
          ),
        );
      expect(answered.response.status(), answered.text.slice(0, 400)).toBe(200);

      await page.waitForFunction(
        () => {
          const cy = (window as unknown as Record<string, unknown>).__cy as CyInstance | undefined;
          return cy != null && cy.edges().length >= 1 && cy.nodes().length >= 2;
        },
        undefined,
        { timeout: 60_000 },
      );
      await testInfo.attach(`rel-chip-${width}.png`, {
        body: await page.screenshot(),
        contentType: "image/png",
      });
    });
  });
}
