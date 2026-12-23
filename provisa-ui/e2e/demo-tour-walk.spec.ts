// Copyright (c) 2026 Kenneth Stott
// Canary: 95cd2a55-8bc2-4472-bcfb-869b0020cd8e
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2010: a demo's whole tour, walked as a visitor walks it: Next on every card, in a sandbox of
// the demo on a tier of this spec's own (tests/integration/demo_tour_tier.py): retail's two-region
// tier, and the plain sandbox tier for realcustomers, whose steps open entities and graphs, and for
// banksecrecy, whose steps open the scans of a regulation and its terms by name.
// A step that stalls, shows an error or answers no rows fails by its key. The browser loads this
// lane's UI, its requests sent to that tier.

import { spawn, type ChildProcess } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import type { Page, Response } from "playwright/test";
import { test, expect, UI_URL } from "./coverage";

const REPO = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../..");

interface Visit {
  url: string;
  token: string;
  org_id: string;
}

const COPY = (
  JSON.parse(
    fs.readFileSync(path.join(REPO, "provisa-ui/src/i18n/locales/en/tour.json"), "utf8"),
  ) as { tour: { steps: Record<string, { title: string }> } }
).tour.steps;

/** What Find terms shows of a scan stopped by the visitor (REQ-2201): a find_terms step starts a
 *  scan and stops it, then explains the stopped scan, so this is its anchor, not an error. */
const STOPPED_BY_VISITOR = (
  JSON.parse(
    fs.readFileSync(path.join(REPO, "provisa-ui/src/i18n/locales/en/findTerms.json"), "utf8"),
  ) as { findTerms: { failed: string } }
).findTerms.failed.replace("{{error}}", "cancelled by ");

interface Step {
  key: string;
  sql: boolean;
  cypher: boolean;
  /** A find_terms step: it starts a scan and stops it. */
  findTerms: boolean;
  /** The operation its example query names, for a step that runs one. */
  graphql: string | null;
}

/** The tour's steps in order: each one's key, and the statement it runs. */
function stepsOf(demo: string): Step[] {
  const home = path.join(REPO, "demo/named", demo);
  return fs
    .readFileSync(path.join(home, "tour.yaml"), "utf8")
    .split(/^- key: /m)
    .slice(1)
    .map((step) => {
      const example = step.match(/^ {2}example: (\S+)/m);
      return {
        key: step.slice(0, step.indexOf("\n")).trim(),
        sql: /^ {2}sql:/m.test(step),
        cypher: /^ {2}cypher:/m.test(step),
        findTerms: /^ {2}find_terms:/m.test(step),
        graphql: example === null ? null : operationOf(home, example[1]),
      };
    });
}

function operationOf(home: string, example: string): string {
  const query = fs.readFileSync(path.join(home, "queries", `${example}.graphql`), "utf8");
  const named = query.match(/^query (\w+)/m);
  if (named === null) throw new Error(`${example}.graphql names no query`);
  return named[1];
}

let tier: ChildProcess | null = null;
let visit: Visit;

/** The demo's bundle (its stores, its seed, its template) built and served, a sandbox opened on it. */
async function serve(demo: string): Promise<void> {
  test.setTimeout(45 * 60_000);
  tier = spawn(
    path.join(REPO, ".venv/bin/python"),
    ["-m", "tests.integration.demo_tour_tier", demo],
    { cwd: REPO, stdio: ["ignore", "pipe", "inherit"] },
  );
  const started = tier;
  visit = await new Promise<Visit>((resolve, reject) => {
    let said = "";
    started.stdout!.on("data", (d: Buffer) => {
      said += d.toString();
      const line = said.match(/^SANDBOX (.+)$/m);
      if (line) resolve(JSON.parse(line[1]) as Visit);
    });
    started.on("exit", (code) =>
      reject(new Error(`the demo's tier exited (${code}):\n${said.slice(-6000)}`)),
    );
  });
}

async function stopServing(): Promise<void> {
  test.setTimeout(5 * 60_000);
  const started = tier;
  if (started === null || started.exitCode !== null) return;
  const gone = new Promise((resolve) => started.on("exit", resolve));
  started.kill("SIGTERM");
  await gone;
}

/** Send every request the page makes of the API to the tier; the UI's own files stay the lane's. */
async function servedByTheTier(page: Page): Promise<void> {
  await page.route(
    (url) => url.origin === UI_URL && !/^\/(@|src\/|node_modules\/)/.test(url.pathname),
    (route) => {
      const request = route.request();
      if (!["fetch", "xhr", "eventsource"].includes(request.resourceType())) {
        return route.fallback();
      }
      return route.fallback({ url: request.url().replace(UI_URL, visit.url) });
    },
  );
}

/** The card of step `at`, waited for; a step that stops instead fails with what it says. */
async function cardOf(page: Page, steps: Step[], at: number): Promise<void> {
  const { key } = steps[at];
  const counter = `(${at + 1}/${steps.length})`;
  const card = page.locator(".driver-popover");
  const stuck = page.locator(".tour-status-overlay .tour-status-btn.primary");
  const last = at === steps.length - 1;
  const shown = last
    ? card.getByTestId("tour-where-next-own")
    : card.locator(".driver-popover-next-btn", { hasText: counter });
  await expect(shown.or(stuck), `${key}: neither its card nor a reason came`).toBeVisible({
    timeout: 90_000,
  });
  if (await stuck.isVisible()) {
    const said = await page.locator(".tour-status-message").innerText();
    // The selector the step's wait timed out on, when one did (REQ-2052).
    const waitedOn = page.getByTestId("tour-status-waited-on");
    const on = (await waitedOn.count()) ? ` (waited on ${await waitedOn.innerText()})` : "";
    throw new Error(`${key} (${at + 1}/${steps.length}) stopped at ${page.url()}: ${said}${on}`);
  }
  await expect(card.locator(".driver-popover-title"), key).toHaveText(COPY[key].title);
}

/** Whatever the page shows as an error: a red alert, a refused statement, a page read that failed. */
async function errorsShown(page: Page): Promise<string[]> {
  return page.evaluate(() =>
    [
      ...document.querySelectorAll<HTMLElement>(
        '[role="alert"][style*="red"], [data-testid="sql-results-error"], [data-page-read-error]',
      ),
    ]
      .filter((shown) => shown.offsetParent !== null)
      .map((shown) => shown.innerText),
  );
}

/** Walk `demo`'s tour, Next on every card. `arrived`: what the demo asserts of a step of its own,
 * given the step before it. */
async function walk(
  page: Page,
  demo: string,
  arrived: (before: string | undefined) => Promise<void>,
): Promise<void> {
  const steps = stepsOf(demo);
  await servedByTheTier(page);

  // The answer to the last query each explorer sent, by the GraphQL operation or the Cypher text.
  type GraphqlAnswer = { errors?: unknown; data?: Record<string, unknown> };
  const graphql = new Map<string, Promise<GraphqlAnswer>>();
  // One result a statement ("results": "each"); a step's Cypher is one statement.
  type CypherAnswers = { results: { status: number; body: { rows?: unknown[] } }[] };
  let cypher: Promise<CypherAnswers> | null = null;
  page.on("response", (response: Response) => {
    const sent = response.request();
    if (new URL(sent.url()).pathname === "/data/cypher" && sent.method() === "POST") {
      cypher = response.json();
    }
    if (!sent.url().endsWith("/data/graphql")) return;
    for (const { graphql: operation } of steps) {
      if (operation !== null && sent.postData()?.includes(operation)) {
        graphql.set(operation, response.json());
      }
    }
  });

  const fragment = new URLSearchParams({
    provisa_sandbox: visit.token,
    provisa_sandbox_org: visit.org_id,
  });
  await page.goto(`${UI_URL}/?tour=1#${fragment.toString()}`);

  for (const [at, step] of steps.entries()) {
    await test.step(`${at + 1}/${steps.length} ${step.key}`, async () => {
      await cardOf(page, steps, at);
      const errors = await errorsShown(page);
      // The scan a find_terms step stopped, shown stopped by the visitor: exactly one, and only on
      // that step. A scan stopped for any other reason (the model's error) is an error.
      const stopped = errors.filter((shown) => shown.startsWith(STOPPED_BY_VISITOR));
      expect(stopped.length, `${step.key} shows the scan it stopped`).toBe(step.findTerms ? 1 : 0);
      expect(
        errors.filter((shown) => !stopped.includes(shown)),
        `${step.key} shows an error`,
      ).toEqual([]);
      if (step.sql) {
        const rows = page.locator(
          '.sql-results-table tbody tr:not([data-testid="results-grid-empty"])',
        );
        expect(await rows.count(), `${step.key} answers no rows`).toBeGreaterThan(0);
      }
      if (step.graphql !== null) {
        const answered = graphql.get(step.graphql);
        expect(answered, `${step.key} shows its card before its query answered`).toBeDefined();
        const answer = (await answered)!;
        expect(answer.errors, step.key).toBeUndefined();
        const rows = Object.values(answer.data!)[0] as unknown[];
        expect(rows.length, `${step.key} answers no rows`).toBeGreaterThan(0);
      }
      if (step.cypher) {
        await expect
          .poll(() => cypher !== null, { message: `${step.key} sends no query`, timeout: 60_000 })
          .toBe(true);
        const [answer] = (await cypher)!.results;
        expect(answer.status, step.key).toBe(200);
        expect(answer.body.rows!.length, `${step.key} answers no rows`).toBeGreaterThan(0);
        cypher = null;
      }
      await arrived(steps[at - 1]?.key);
      if (at < steps.length - 1) await page.locator(".driver-popover-next-btn").click();
    });
  }
}

test.describe("retail", () => {
  test.beforeAll(() => serve("retail"));
  test.afterAll(stopServing);

  test("the retail tour runs through, Next on every card", async ({ page }) => {
    test.setTimeout(25 * 60_000);
    const header = page.getByTestId("role-selector-trigger");
    // The role a step picked is what the steps after it run as.
    await walk(page, "retail", async (before) => {
      if (before === "retailAsAnalyst") await expect(header).toContainText("group_analyst");
      if (before === "retailEveryRole") await expect(header).not.toContainText("group_analyst");
      if (before === "retailAsEuReviewer") {
        await expect(page.getByTestId("sql-role")).toHaveValue("reviewer + region__eu");
      }
      if (before === "retailAsAdmin") {
        await expect(page.getByTestId("sql-role")).toHaveValue("All");
      }
    });

    // The tour over, the lists are the visitor's own again: the region they are connected to, whose
    // selection hides the EU's source.
    await page.getByTestId("tour-where-next-own").click();
    await expect(page.locator(".driver-popover")).toHaveCount(0);
    await page.goto(`${UI_URL}/sources`);
    await expect(page.getByTestId("sources-row-us-shop")).toBeVisible();
    await expect(page.getByTestId("sources-row-eu-shop")).toHaveCount(0);
  });
});

test.describe("realcustomers", () => {
  test.beforeAll(() => serve("realcustomers"));
  test.afterAll(stopServing);

  test("the realcustomers tour runs through, Next on every card", async ({ page }) => {
    test.setTimeout(25 * 60_000);
    await walk(page, "realcustomers", async () => {});
    await page.getByTestId("tour-where-next-own").click();
    await expect(page.locator(".driver-popover")).toHaveCount(0);
  });
});

test.describe("banksecrecy", () => {
  test.beforeAll(() => serve("banksecrecy"));
  test.afterAll(stopServing);

  test("the banksecrecy tour runs through, Next on every card", async ({ page }) => {
    test.setTimeout(25 * 60_000);
    // Each term step's card is over the term it names: "transaction in currency" sorts past the
    // Ontology list's first fifty, where a row to click never was.
    const opened: Record<string, string> = {
      banksecrecyGrounded: "transaction in currency",
      banksecrecyBusinessDay: "business day",
      banksecrecyRecap: "currency transaction report",
    };
    const steps = stepsOf("banksecrecy").map((s) => s.key);
    await walk(page, "banksecrecy", async (before) => {
      const key = steps[before === undefined ? 0 : steps.indexOf(before) + 1];
      if (key in opened) {
        await expect(page.getByTestId("glossary-detail"), key).toHaveAttribute(
          "data-glossary-open",
          opened[key],
        );
      }
    });
    await page.getByTestId("tour-where-next-own").click();
    await expect(page.locator(".driver-popover")).toHaveCount(0);
  });
});
