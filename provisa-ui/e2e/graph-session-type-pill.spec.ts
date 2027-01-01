// Copyright (c) 2026 Kenneth Stott
// Canary: 27cdd100-920d-4cea-9239-5e671cb01c36
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { test, expect, BACKEND_URL } from "./coverage";
import type { Page } from "@playwright/test";

/**
 * REQ-2176: on the Cypher page, a click on a relationship type of the user's graph session runs a
 * statement that returns its relationships with both ends, so the page draws them.
 */

type CyInstance = { nodes: () => { length: number }; edges: () => { length: number } };

/** ``method`` ``path`` as the page itself sends it, so in the page user's own graph session. */
const send = (page: Page, method: string, path: string, body?: unknown) =>
  page.evaluate(
    async ([m, p, b]) => {
      const res = await fetch(p as string, {
        method: m as string,
        headers: { "Content-Type": "application/json" },
        body: b === undefined ? undefined : JSON.stringify(b),
      });
      return { status: res.status, text: await res.text() };
    },
    [method, path, body] as const,
  );

test("a session type's pill draws its relationship between its two nodes", async ({
  page,
  request,
}, testInfo) => {
  test.setTimeout(180_000);
  const schema = (await (await request.get(`${BACKEND_URL}/data/graph-schema`)).json()) as {
    node_labels: { table_label: string }[];
    relationship_types: { type: string }[];
  };
  // Neither is the model's, so the statement below makes them in the session.
  expect(schema.node_labels.map((n) => n.table_label)).not.toContain("Person");
  expect(schema.relationship_types.map((r) => r.type)).not.toContain("KNOWS");

  await page.goto("/graph");
  await expect(page.getByTestId("graph-session")).toBeVisible({ timeout: 90_000 });
  expect((await send(page, "DELETE", "/data/cypher/session")).status).toBe(200);
  try {
    const made = await send(page, "POST", "/data/cypher", {
      query: "CREATE (:Person {name: 'Ann'})-[:KNOWS]->(:Person {name: 'Bo'})",
      variables: {},
    });
    expect(made.status, made.text.slice(0, 400)).toBe(200);
    await page.reload();

    const pill = page.getByTestId("graph-session-type-KNOWS");
    await expect(pill).toHaveText("KNOWS(1)", { timeout: 90_000 });
    await pill.click();
    await page.waitForFunction(
      () => {
        const cy = (window as unknown as Record<string, unknown>).__cy as CyInstance | undefined;
        return cy != null && cy.nodes().length === 2 && cy.edges().length === 1;
      },
      undefined,
      { timeout: 60_000 },
    );
    await testInfo.attach("session-type-pill.png", {
      body: await page.screenshot(),
      contentType: "image/png",
    });
  } finally {
    await send(page, "DELETE", "/data/cypher/session");
  }
});
