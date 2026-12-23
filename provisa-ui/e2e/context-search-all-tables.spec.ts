// Copyright (c) 2026 Kenneth Stott
// Canary: ffd4b9f9-2005-46e7-b827-1e27b739d54b
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2282 (THE LIST GROWS, SCORE IS A COLUMN): on the default demo, a search for a word that
// tables of two databases hold, with Tables = All, lists the rows of both with nothing to click:
// the pet store's inquiries (SQLite) and the shelter's animal breeds (GraphQL).

import { test, expect, BACKEND_URL } from "./coverage";

const QUESTION = "socialization";

test.describe.configure({ timeout: 300_000 });

test("a search of all tables lists the rows of every database that holds the word", async ({
  page,
  request,
}) => {
  // A column is searched once its embeddings are built, which starts with the server: the command
  // names it as not searched until then.
  await expect
    .poll(
      async () => {
        const answer = await request.post(`${BACKEND_URL}/data/sql`, {
          headers: { "X-Provisa-Role": "org_admin" },
          data: { sql: `select * from provisa.search_text('${QUESTION}', 20, '', '')` },
          timeout: 60_000,
        });
        const text = await answer.text();
        expect(answer.status(), text).toBe(200);
        const rows = JSON.parse(text).data.sql as {
          table: string;
          snippet: string | null;
        }[];
        return [
          ...new Set(rows.filter((r) => r.snippet?.includes(QUESTION)).map((r) => r.table)),
        ].sort();
      },
      { message: "the demo's text is searchable", timeout: 200_000, intervals: [2_000] },
    )
    .toEqual(expect.arrayContaining(["animal_breeds", "inquiries"]));

  await page.goto(`/context/search?q=${QUESTION}`);
  const hits = page.getByTestId("search-hit").filter({ hasText: QUESTION });
  const breed = hits.filter({ hasText: "shelter · animal_breeds · description" });
  await expect(breed).toContainText("daily socialization", { timeout: 60_000 });
  await expect(hits.filter({ hasText: "pet_store · inquiries · message" })).toContainText(
    "Lion 3 socialization history?",
  );
  await expect(page.getByTestId("search-new-results")).toHaveCount(0);
  await expect(breed.getByTestId("search-score")).toHaveText(/^\d\.\d\d$/);
});
