// Copyright (c) 2026 Kenneth Stott
// Canary: 55d489c5-fb35-4089-b0e1-5b6979ef4985
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2282 (A SEARCH PAGE), REQ-2277: Context > Search at 1280 and 1900 wide: the question, the
// Tables field and the button on one line, the domains in the navbar's picker, the results under them with no column past the window, the
// columns not searched below the results, and a result's row open beside the list. The results are
// the search route's streamed answer, in the shape provisa.search_text answers.

import { test, expect } from "./coverage";

test.describe.configure({ timeout: 180_000 });

const column = (over: Record<string, unknown>) => ({
  tableId: 7,
  domainId: "support",
  domain: "support",
  table: "tickets",
  column: "description",
  physicalColumn: "description",
  key: ["id"],
  section: null,
  ...over,
});
const SCOPE = {
  vectorModel: true,
  tagged: true,
  documents: true,
  columns: [
    column({}),
    column({ tableId: 8, domainId: "sales", domain: "sales", table: "call_notes", column: "body" }),
    column({
      tableId: 9,
      table: "library_sections",
      column: "body",
      section: { document: "document_id", heading: "heading", page: "page" },
    }),
  ],
};
const hit = (n: number, over: Record<string, unknown>) => ({
  domain: "support",
  table: "tickets",
  column: "description",
  row_key: String(n),
  snippet:
    "The delivery arrived three days late and two of the boxes were open. The customer asks for " +
    "a refund of the delivery fee, and wants to know who signed for the parcel at the gate.",
  score: 0.9 - n / 100,
  ranked_by: "meaning+keyword",
  mentions: JSON.stringify([
    { entity: "text:entity:organization", key: "acme", name: "Acme Logistics", score: 1 },
    { entity: "text:entity:person", key: "jo", name: "Jo Marsh", score: 1 },
  ]),
  not_searched: null,
  typed: null,
  searched_as: null,
  ...over,
});
const ROWS = [
  ...Array.from({ length: 9 }, (_, i) =>
    hit(
      i,
      i % 2
        ? {
            domain: "sales",
            table: "call_notes",
            column: "body",
            mentions: "[]",
            ranked_by: "keyword",
          }
        : // What matched a row is the server's to say: meaning alone, or a word as well.
          { ranked_by: i === 2 ? "meaning" : "meaning+keyword" },
    ),
  ),
  // REQ-2282 (amended 2026-12-17): a library document's result, named by its document and section.
  hit(50, {
    table: "library_sections",
    column: "body",
    row_key: "41:1",
    mentions: "[]",
    ranked_by: "keyword",
    document: {
      title: "Customer delivery and returns policy for parcels left at the gate",
      heading: "Refunds of delivery fees",
      page: null,
    },
  }),
  ...["transcripts", "reviews"].map((table) => ({
    ...hit(0, { table, column: "text" }),
    row_key: null,
    snippet: null,
    score: null,
    ranked_by: null,
    mentions: null,
    not_searched: "the table declares no key, so its rows cannot be read back by key",
  })),
];
const ROW = {
  id: 0,
  opened_at: "2026-11-02",
  status: "open",
  description: ROWS[0].snippet,
};

for (const width of [1280, 1900]) {
  test(`Search lays out its form, results and open row at ${width}px`, async ({
    page,
  }, testInfo) => {
    await page.route(
      (url) => url.pathname === "/admin/context/search",
      (route) => route.fulfill({ json: SCOPE }),
    );
    // The role's domains: the results' own (the server answers the domains of the columns it
    // searches, REQ-1327), one with no searchable text, and a system domain, which Search never
    // shows (REQ-2277).
    await page.route(
      (url) => url.pathname === "/data/domains",
      (route) => route.fulfill({ json: ["support", "sales", "hr", "meta"] }),
    );
    // The search streams from its own route (REQ-2282, SEARCH STREAMS BY DATABASE): the columns
    // not searched first, then one source's results, then the end.
    await page.route(
      (url) => url.pathname === "/data/sql/search_text",
      (route) =>
        route.fulfill({
          status: 200,
          contentType: "text/event-stream",
          body: [
            { type: "start", sources: ["pg1"], rows: ROWS.filter((r) => r.not_searched !== null) },
            {
              type: "source",
              source: "pg1",
              rows: ROWS.filter((r) => r.not_searched === null),
              remaining: [],
            },
            { type: "done" },
          ]
            .map((message) => `data: ${JSON.stringify(message)}\n\n`)
            .join(""),
        }),
    );
    // The open row is read by its key through SQL.
    await page.route(
      (url) => url.pathname === "/data/sql",
      (route) => {
        const { sql } = route.request().postDataJSON() as { sql: string };
        if (!sql.includes('"support"."tickets"')) return route.continue();
        return route.fulfill({ json: { data: { sql: [ROW] }, columns: Object.keys(ROW) } });
      },
    );
    await page.setViewportSize({ width, height: 900 });
    const shot = async (name: string) =>
      testInfo.attach(`${name}-${width}.png`, {
        body: await page.screenshot({ path: testInfo.outputPath(`${name}-${width}.png`) }),
        contentType: "image/png",
      });
    const overflow = () =>
      page.evaluate(
        () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
      );
    const boxOf = async (testId: string) => (await page.getByTestId(testId).boundingBox())!;

    await page.goto("/context/search?q=late%20delivery");
    await expect(page.getByTestId("search-hit")).toHaveCount(10, { timeout: 90_000 });
    await expect(page.getByTestId("search-document")).toContainText(
      "Customer delivery and returns policy for parcels left at the gate · Refunds of delivery fees",
    );
    await expect(page.getByTestId("search-skipped-row")).toHaveCount(2);
    // SCORE IS A COLUMN (amended 2026-12-22).
    await expect(page.getByTestId("search-score").first()).toHaveText("0.90");
    const foundBy = (row: number) =>
      page.getByTestId("search-hit").nth(row).getByTestId("search-found-by");
    await expect(foundBy(0)).toHaveText(["Meaning", "Keyword"]);
    await expect(foundBy(1)).toHaveText(["Keyword"]);
    await expect(foundBy(2)).toHaveText(["Meaning"]);
    // REQ-2282 (amended 2026-12-14): the domains are the navbar's to narrow, the form has no field.
    await expect(page.getByTestId("navbar-domain-trigger")).toBeVisible();
    await expect(page.getByTestId("search-form").getByLabel("Tables")).toBeVisible();
    await expect(page.getByTestId("search-form").getByLabel("Domains")).toHaveCount(0);
    await shot("search-results");
    expect(await overflow(), "page wider than the window").toBeLessThanOrEqual(0);

    // One line: the question's box and the button share their foot.
    const question = await boxOf("search-question");
    const submit = await boxOf("search-submit");
    expect(Math.abs(question.y + question.height - (submit.y + submit.height))).toBeLessThan(4);
    expect(submit.x, "the button is right of the question").toBeGreaterThan(
      question.x + question.width,
    );
    // The results fit their pane.
    const results = await boxOf("search-results");
    expect(results.x + results.width, "results inside the window").toBeLessThanOrEqual(width);
    const skipped = await boxOf("search-skipped");
    expect(skipped.y, "not searched is below the results").toBeGreaterThanOrEqual(
      results.y + results.height,
    );

    await page.getByTestId("search-snippet").first().click();
    await expect(page.getByTestId("search-row")).toContainText("2026-11-02");
    // Beside the open row the text keeps a readable width; the other columns give way.
    expect(
      (await page.getByTestId("search-hit").first().locator("td").first().boundingBox())!.width,
      "the text's column",
    ).toBeGreaterThan(150);
    await expect
      .poll(
        () =>
          page.evaluate(() => {
            const pane = document.querySelector(".split-pane__list .table-scroll")!;
            return pane.scrollWidth - pane.clientWidth;
          }),
        { message: "the results inside their pane" },
      )
      .toBeLessThanOrEqual(1);
    await shot("search-row");
    expect(await overflow(), "page wider than the window, a row open").toBeLessThanOrEqual(0);

    // Domains unticked in the navbar narrow the search: the statement names the rest. None of
    // them is a domain the scope above says has searchable text, and the page says so.
    await page.getByTestId("navbar-domain-trigger").click();
    for (const id of ["sales", "support"])
      await page.locator(`input[data-testid="navbar-domain-item-${id}"]`).uncheck();
    await expect(page.getByTestId("search-nothing-in-domains")).toContainText("Domains picker");
    const statement = page.getByTestId("search-sql");
    await expect(statement).not.toContainText("20, '', ''");
    await expect(statement, "a domain the picker does not offer").not.toContainText("meta");
    await shot("search-nothing-in-domains");
    expect(await overflow(), "page wider than the window, narrowed").toBeLessThanOrEqual(0);
  });
}
