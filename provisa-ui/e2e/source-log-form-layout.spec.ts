// Copyright (c) 2026 Kenneth Stott
// Canary: 9d3f6a10-72be-4c84-a5e1-0b8c4f27d963
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2451: the two places a log is set up, laid out at 1280 and 1900 wide: a Logs source of one log
// in files, which points to the registered sources that hold their own (and has no link where there
// is none), one kept with a preset, and the log section of a PostgreSQL and a Snowflake source.

import { test, expect } from "./coverage";
import { clickHeadAction } from "./source-to-query-helpers";

test.describe.configure({ timeout: 240_000 });

const SHOTS = process.env.PROVISA_RENDER_DIR;
const HELD = {
  "orders-pg": {
    logs: [
      {
        kind: "query",
        table_id: 0,
        table: "orders_pg_query_log",
        read_at: "2026-12-23T14:00:00+00:00",
        rows: 128340,
        error: null,
      },
    ],
    offers: [],
  },
  "billing-pg": { logs: [], offers: [{ logs_source: "billing-files", kind: "query" }] },
  warehouse: {
    logs: [
      {
        kind: "query",
        table_id: 0,
        table: "warehouse_query_log",
        read_at: null,
        rows: null,
        error: "the query log of warehouse: no privilege on SNOWFLAKE.ACCOUNT_USAGE.QUERY_HISTORY",
      },
    ],
    offers: [],
  },
} as const;
const LOGIN = { username: "LOG_READER", password: "${secret:SF_LOGS}", role: "AUDITOR" };
const SOURCES = [
  {
    id: "orders-pg",
    type: "postgresql",
    log: { on: true, glob: "/var/log/postgresql/*.log", line_prefix: "%m [%p] %u@%d " },
  },
  { id: "billing-pg", type: "postgresql", log: null },
  { id: "warehouse", type: "snowflake", log: { on: true, credential: LOGIN } },
];
/** A log source from a configuration file, for a database nobody registered. */
const KEPT = {
  preset: "postgresql",
  glob: "/var/log/ledger/*.log",
  describes: "ledger",
  line_prefix: "%m [%p] %u@%d ",
};

for (const width of [1280, 1900]) {
  test(`a log is set up from files and from its source at ${width}px`, async ({
    page,
  }, testInfo) => {
    const wide: string[] = [];
    const shot = async (name: string) => {
      const file = `log-${name}-${width}.png`;
      const body = await page.screenshot({
        animations: "disabled",
        ...(SHOTS ? { path: `${SHOTS}/${file}` } : {}),
      });
      await testInfo.attach(file, { body, contentType: "image/png" });
      const outside = await page.evaluate(() => {
        const form = document.querySelector("form.form-layout, .form-read");
        if (!form) return ["no form"];
        const edge = form.getBoundingClientRect();
        return [...form.querySelectorAll<HTMLElement>(".form-field, .mantine-Input-wrapper")]
          .map((f) => [f.textContent, f.getBoundingClientRect()] as const)
          .filter(
            ([, at]) => at.width > 0 && (at.right > edge.right + 1 || at.left < edge.left - 1),
          )
          .map(([text]) => `outside the form: ${text}`);
      });
      wide.push(...outside.map((m) => `${name}: ${m}`));
    };
    await page.setViewportSize({ width, height: 1000 });
    let holders = false;
    // No PostgreSQL or Snowflake runs here: a registered source of the instance is listed as each.
    await page.route("**/admin/graphql", async (route) => {
      const response = await route.fetch();
      const body = (await response.json()) as { data?: { sources?: { id: string }[] } };
      const base = body.data?.sources?.find((s) => s.id === "pet-store-sqlite");
      if (base)
        body.data!.sources!.push({
          ...base,
          ...{ id: "ledger-files", type: "logs", path: null, mappingJson: JSON.stringify(KEPT) },
        } as { id: string });
      if (base && holders)
        for (const { id, type, log } of SOURCES)
          body.data!.sources!.push({
            ...base,
            ...{
              id,
              type,
              isSystem: false,
              path: null,
              host: "db.example.com",
              port: 5432,
              database: "app",
            },
            ...{ mappingJson: log ? JSON.stringify({ log: { query: log } }) : null },
          } as { id: string });
      return route.fulfill({ response, json: body });
    });
    await page.route("**/admin/logs/held?*", (route) => {
      const id = new URL(route.request().url()).searchParams.get("source") as keyof typeof HELD;
      return route.fulfill({ json: HELD[id] });
    });

    const postgresqlFormat = async () => {
      await page.getByTestId("logs-glob").fill("/var/log/billing/*.log");
      await page.getByTestId("logs-format").click();
      await page.getByRole("option", { name: "PostgreSQL log (stderr)" }).click();
      await expect(page.getByTestId("logs-database-note")).toBeVisible();
    };

    // No registered source can read its own log: the note stands alone.
    await page.goto("/sources?new=logs");
    await expect(page.getByTestId("logs-held-note")).toBeVisible({ timeout: 90_000 });
    await expect(page.getByTestId("logs-held-note").getByRole("link")).toHaveCount(0);
    await expect(page.getByPlaceholder("Loading formats…")).toHaveCount(0);
    await shot("files-add-no-holder");
    await postgresqlFormat();
    await shot("files-postgresql-no-holder");
    await page.getByRole("link", { name: "New PostgreSQL source" }).click();
    await expect(page.getByTestId("sources-type-select")).toHaveValue("postgresql");
    await expect(page).toHaveURL(/new=postgresql/);

    holders = true;
    await page.goto("/sources?new=logs");
    await expect(page.getByTestId("logs-held-note")).toBeVisible({ timeout: 90_000 });
    await expect(page.getByTestId("logs-held-note").getByRole("link")).toHaveCount(3);
    await expect(page.getByPlaceholder("Loading formats…")).toHaveCount(0);
    await shot("files-add");
    await postgresqlFormat();
    await expect(page.getByTestId("logs-database-note").getByRole("link")).toHaveCount(3);
    await shot("files-postgresql");

    // The note's link opens the source at the section that holds its log.
    await page.getByTestId("logs-held-note").getByRole("link", { name: "orders-pg" }).click();
    await expect(page.getByTestId("source-read")).toBeVisible({ timeout: 90_000 });
    await expect(page.getByText(/128,340 rows, last read/)).toBeVisible();
    await shot("held-read-postgresql");
    await clickHeadAction(page.getByTestId("source-detail-edit"));
    await expect(page.getByTestId("held-log-glob")).toBeVisible();
    await expect(page.getByPlaceholder("Loading formats…")).toHaveCount(0);
    await shot("held-edit-postgresql");

    await page.goto("/sources?expanded=ledger-files");
    await expect(page.getByTestId("logs-kept")).toBeVisible({ timeout: 90_000 });
    await shot("kept-read");
    await clickHeadAction(page.getByTestId("source-detail-edit"));
    await expect(page.getByTestId("logs-glob")).toHaveValue(KEPT.glob);
    await expect(page.getByPlaceholder("Loading formats…")).toHaveCount(0);
    await shot("kept-edit");

    await page.goto("/sources?expanded=billing-pg&section=settings");
    await expect(page.getByTestId("held-log-offer")).toBeVisible({ timeout: 90_000 });
    await shot("held-offer");

    await page.goto("/sources?expanded=warehouse&section=settings");
    await expect(page.getByText(/warehouse_query_log: not read yet/)).toBeVisible({
      timeout: 90_000,
    });
    await shot("held-read-snowflake");
    await clickHeadAction(page.getByTestId("source-detail-edit"));
    await expect(page.getByTestId("held-log-username")).toHaveValue("LOG_READER");
    await expect(page.getByTestId("held-log-error")).toBeVisible();
    await shot("held-edit-snowflake");
    // The page goes on reading in the background: a read the test answers is let finish, not cut off.
    await page.unrouteAll({ behavior: "wait" });
    expect(wide).toEqual([]);
  });
}
