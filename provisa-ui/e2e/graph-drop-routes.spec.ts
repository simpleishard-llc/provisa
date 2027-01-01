// Copyright (c) 2026 Kenneth Stott
// Canary: eab23dc4-8a47-4fac-becb-6afdd7934f25
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import type { Page, Request } from "@playwright/test";
import { test, expect } from "./coverage";
import { answersTo, refusedStatements, type Answer } from "./response-body";

/**
 * REQ-1586 (amended 2026-12-30): a label dropped further than one relationship away is joined by the
 * shortest path through each table next to either end, the same whichever of the two is dropped. The
 * maintainer's case: Employees onto Pets, then Pets onto Employees. The paths left out are named.
 */

const PETS = "PetStore:Pets";
const EMPLOYEES = "Shelter:Employees";
test.describe.configure({ timeout: 240_000 });

const queryOf = (request: { postDataJSON: () => unknown }) =>
  (request.postDataJSON() as { query?: string } | null)?.query ?? "";

/** Draw ``held``, drop ``dropped`` on it, and return the query it ran, answered. */
async function dropOn(page: Page, held: string, dropped: string): Promise<string> {
  await page.goto("/graph");
  const pill = page.getByTestId(`graph-label-${held}`);
  await expect(pill).toBeVisible({ timeout: 90_000 });
  const isCypher = (request: Request) =>
    new URL(request.url()).pathname === "/data/cypher" && request.method() === "POST";
  const first = page.waitForResponse((r) => isCypher(r.request()), { timeout: 120_000 });
  await pill.click();
  expect((await first).status()).toBe(200);
  // Read in the test process: Chromium evicted this answer's body from its inspector cache even
  // when read as it arrived (run 53144029823).
  const answers = await answersTo(page, "/data/cypher");
  // The query is read as the page sends it: a route may answer it with another query's rows.
  const sent = page
    .waitForRequest((r) => isCypher(r) && queryOf(r).includes("OPTIONAL MATCH"), {
      timeout: 120_000,
    })
    .then((request) => ({ request, query: queryOf(request) }));
  await page.getByTestId(`graph-label-${dropped}`).dragTo(page.locator(".gf-frame").first());
  const { request, query } = await sent;
  let answer: Answer;
  do answer = await answers.next();
  while (answer.request !== request);
  await answers.stop();
  expect(answer.status, answer.text.slice(0, 400)).toBe(200);
  expect(refusedStatements(answer.text), query).toEqual([]);
  return query;
}

/** The types each path takes, from the pets' end. */
const routes = (query: string, reversed: boolean) =>
  [...query.matchAll(/OPTIONAL MATCH (.*)/g)]
    .map(([, path]) => [...path.matchAll(/\[\w+:(\w+)\]/g)].map(([, type]) => type))
    .map((types) => (reversed ? types.reverse() : types).join(" "))
    .sort();

test("two labels are joined by the same paths whichever is dropped", async ({ page }) => {
  const there = await dropOn(page, PETS, EMPLOYEES);
  expect(there).toContain("Shelter:AnimalBreeds");
  const back = await dropOn(page, EMPLOYEES, PETS);
  expect(routes(back, true)).toEqual(routes(there, false));
});

for (const width of [1280, 1900]) {
  test(`names the paths left out, at ${width}px`, async ({ page }, testInfo) => {
    // Six more ways round, of labels the model does not have: the drop's own query is answered with
    // the rows of the query before it.
    const extra = [1, 2, 3, 4, 5, 6].map((n) => `Shelter:Way${n}`);
    let before = "";
    await page.route("**/data/graph-schema*", async (route) => {
      const answer = await route.fetch();
      const schema = await answer.json();
      const like = schema.node_labels.find(
        (n: { domain_label: string; table_label: string }) =>
          `${n.domain_label}:${n.table_label}` === EMPLOYEES,
      );
      const rel = schema.relationship_types[0];
      for (const label of extra) {
        const tableLabel = label.split(":")[1];
        schema.node_labels.push({ ...like, label, table_label: tableLabel });
        for (const end of [PETS, EMPLOYEES])
          schema.relationship_types.push({
            ...rel,
            type: `VIA_${tableLabel.toUpperCase()}`,
            source: label,
            target: end,
            join: `${label}-${end}`,
          });
      }
      await route.fulfill({ response: answer, json: schema });
    });
    await page.route(/\/data\/cypher(\?|$)/, async (route) => {
      const query = queryOf(route.request());
      if (!query.includes("OPTIONAL MATCH")) {
        before = query;
        return route.fallback();
      }
      const body = { ...(route.request().postDataJSON() as object), query: before };
      // fallback, not fetch: answersTo's context route reads the answer.
      return route.fallback({ postData: JSON.stringify(body) });
    });
    await page.setViewportSize({ width, height: 1000 });
    await dropOn(page, PETS, EMPLOYEES);
    const notice = page.getByTestId("graph-frame-drop-notice");
    await expect(notice).toContainText(`(${PETS})-[:`);
    await expect(page.getByTestId("graph-frame-error")).toHaveCount(0);
    await testInfo.attach(`drop-routes-${width}.png`, {
      body: await page.screenshot(),
      contentType: "image/png",
    });
    const over = await page.evaluate(
      () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
    );
    expect(over, "page wider than the window").toBeLessThanOrEqual(0);
    await page.unrouteAll({ behavior: "wait" });
  });
}
