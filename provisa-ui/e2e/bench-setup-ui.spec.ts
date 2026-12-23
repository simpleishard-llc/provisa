// Copyright (c) 2026 Kenneth Stott
// Canary: 85bfd4b0-2d59-4ed6-b41a-e66ae15eb2c4
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2396, claim 4 (setup ease), REQ-2400: Provisa's admin-UI path to one data source with all
// its tables and no relationship discovery, counted the way Hasura's console path is, on a fresh
// install: the UI is routed to the backend playwright.config.ts boots from the install skeleton
// (domains off, nothing registered). The bench PostgreSQL with the TLC trips comes up in a container
// of this spec's own; then, in the browser only, the source is registered from its connection URI,
// its two tables published (aggregates are on by default, REQ-2400) and the setup flow's Review
// samples step skipped. The restricted role, the row rule and the relationship of the bench API are
// outside this measure (maintainer 2026-12-22). Every click, typed field and pick goes through one
// recorder, and the recorded path must equal the console steps of
// demo/named/perf/bench/setup-effort/provisa-ui/steps.yaml, page for page: a UI that takes a step
// the manifest does not list fails here, and the report's Provisa UI row is that manifest's tally.
// The forms the manifest names are then asked of the backend the UI configured, and each must give
// the rows PostgreSQL gives (setup_effort.py ui-check, the harness every product is checked with).
//
// Hasura v2 CE's console is measured the same way, to the same place (maintainer 2026-12-22): the
// engine starts with only its metadata database and no source (setup_effort.py hasura-up runs
// hasura-ui/steps.yaml's own start command), then, in the browser only, the same bench database is
// connected by its URL and both tables tracked. Its recorded path must equal the console steps of
// demo/named/perf/bench/setup-effort/hasura-ui/steps.yaml, and the same forms must give PostgreSQL's
// rows from it.

import { execFileSync } from "node:child_process";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

import type { Locator, Page } from "@playwright/test";
import { test, expect, FRESH_BACKEND_URL, routeUiToFreshBackend } from "./coverage";
import { E2E_HOST_PORTS } from "./demo-source-containers";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../..");
const PYTHON = path.join(ROOT, ".venv", "bin", "python");
const HARNESS = path.join(
  ROOT,
  "demo",
  "named",
  "perf",
  "bench",
  "setup-effort",
  "setup_effort.py",
);
const PRODUCT = "provisa-ui";
const DB_NAME = "provisa-e2e-bench-setup-pg";
const DB_PORT = E2E_HOST_PORTS.benchSetup.postgresql;
const HASURA_PRODUCT = "hasura-ui";
// The Hasura engine's container and the docker network it shares with the database.
const HASURA_NAME = "provisa-e2e-bench-setup-hasura";
const HASURA_PORT = E2E_HOST_PORTS.benchSetup.hasura;
// The TLC downloads, kept between runs (checksums are verified on every load).
const TLC_CACHE = path.join(os.homedir(), ".cache", "provisa-bench", "tlc");

interface Db {
  host: string;
  port: number;
  database: string;
  user: string;
  password: string;
}

interface ConsoleStep {
  action: string;
  input: "click" | "type" | "pick";
  page: string | null;
}

function harness(...args: string[]): string {
  try {
    return execFileSync(PYTHON, [HARNESS, ...args], { encoding: "utf8", stdio: "pipe" });
  } catch (e) {
    const { stdout, stderr } = e as { stdout: string; stderr: string };
    throw new Error(`setup_effort.py ${args.join(" ")} failed:\n${stdout}\n${stderr}`, {
      cause: e,
    });
  }
}

/** The admin UI's page: the first segment of the address (/sources). */
function firstSegment(url: URL): string {
  return `/${url.pathname.split("/")[1] ?? ""}`;
}

/** Every action a user takes in the browser, with the page it is taken on. A UI whose pages the
 * manifest does not count records none (Hasura's console: every address is under /console). */
class Recorder {
  readonly steps: ConsoleStep[] = [];
  constructor(
    private readonly page: Page,
    private readonly pageOf: (url: URL) => string | null = firstSegment,
  ) {}

  private record(action: string, input: ConsoleStep["input"]): void {
    this.steps.push({ action, input, page: this.pageOf(new URL(this.page.url())) });
  }

  /** Opening the UI's address: recorded on the page it lands on, once ``ready`` shows. */
  async open(url: string, action: string, ready = ".page-header"): Promise<void> {
    await this.page.goto(url);
    await this.page.waitForSelector(ready, { timeout: 60000 });
    this.record(action, "click");
  }

  /** The browser's reload of the page as the address bar has it, a step the user has to take. */
  async reload(action: string): Promise<void> {
    this.record(action, "click");
    await this.page.reload();
    await this.page.waitForSelector(".page-header", { timeout: 60000 });
  }

  async click(target: Locator, action: string): Promise<void> {
    this.record(action, "click");
    await target.click();
  }

  async type(target: Locator, value: string, action: string): Promise<void> {
    this.record(action, "type");
    await target.fill(value);
  }

  async select(target: Locator, value: string, action: string): Promise<void> {
    this.record(action, "pick");
    await target.selectOption(value);
  }

  /** A pick from a list that is already open: the option's click is the one action. */
  async pickOption(option: Locator, action: string): Promise<void> {
    this.record(action, "pick");
    await option.click();
  }

  /** A pick from a dropdown field: opening it and choosing the option are one action, as a native
   * select's are. */
  async pickFrom(field: Locator, option: string, action: string): Promise<void> {
    this.record(action, "pick");
    await field.click();
    await this.page
      .getByRole("option", { name: option, exact: true })
      .and(this.page.locator(":visible"))
      .first()
      .click();
  }
}

let db: Db;
let hasura: { url: string; database_url: string };

// An action whose target never appears fails in half a minute, not at the test's end.
test.use({ actionTimeout: 30000, screenshot: "only-on-failure" });

test.beforeAll(() => {
  test.setTimeout(600000);
  // docker rm -f: a container left by an interrupted run is removed, and no container is no error.
  harness("hasura-down", "--name", HASURA_NAME, "--pg-name", DB_NAME);
  harness("ui-db-down", "--name", DB_NAME);
  db = JSON.parse(
    harness("ui-db-up", "--name", DB_NAME, "--port", String(DB_PORT), "--cache-dir", TLC_CACHE),
  );
  // Hasura, started as hasura-ui/steps.yaml's start command says: its metadata database only, no
  // source. It comes up here, before any page loads: its docker network and container change the
  // host's interfaces, and Chromium aborts a load in flight when they change (ERR_NETWORK_CHANGED,
  // run 51177595466, when it came up inside the test). The link-local addresses its interfaces get
  // stay tentative a second or two after it answers, and their settling changed the host's
  // addresses under the first page load (run 51187168331): ui-db-up and hasura-up return only once
  // no host address is tentative.
  hasura = JSON.parse(
    harness(
      "hasura-up",
      "--name",
      HASURA_NAME,
      "--pg-name",
      DB_NAME,
      "--pg-port",
      String(DB_PORT),
      "--port",
      String(HASURA_PORT),
    ),
  );
});

test.afterAll(() => {
  harness("hasura-down", "--name", HASURA_NAME, "--pg-name", DB_NAME);
  harness("ui-db-down", "--name", DB_NAME);
});

test("a fresh install's admin UI creates the source and all its tables in the manifest's console steps, and they answer the forms", async ({
  page,
}) => {
  test.setTimeout(900000);
  await page.addInitScript(() => localStorage.setItem("provisa_tour_seen", "true"));
  // The fresh-install backend: domains off, nothing registered (playwright.config.ts).
  await routeUiToFreshBackend(page);
  const ui = new Recorder(page);
  await ui.open("/", "Open the admin UI");
  await expect(page).toHaveURL(/\/sources/);

  // The source, from its connection URI: the URI field fills the detail fields and proposes the id
  // when it loses focus (REQ-2400). The port is in the URI because the bench database is not on 5432.
  await ui.click(page.getByTestId("sources-add-toggle"), "Click + Source");
  await ui.pickOption(page.getByTestId("source-type-option-postgresql").first(), "Pick PostgreSQL");
  const uri =
    `postgresql://${encodeURIComponent(db.user)}:${encodeURIComponent(db.password)}` +
    `@${db.host}:${db.port}/${db.database}`;
  const uriField = page.getByTestId("source-uri-input");
  await ui.click(uriField, "Click the URI field");
  await ui.type(uriField, uri, "Paste the URI");
  await ui.click(page.getByTestId("sources-submit"), "Click Save");
  await expect(page.getByTestId("source-setup-register-step")).toBeVisible({ timeout: 60000 });
  // Domains off: the Register step asks no domain, and both tables are selected.
  await expect(page.getByTestId("register-table-domain-select")).toHaveCount(0);
  await ui.click(
    page.getByRole("button", { name: "Register 2 tables" }),
    "Click Register 2 tables",
  );
  await expect(page.getByRole("button", { name: "Reviewed data" })).toBeVisible({
    timeout: 120000,
  });
  // Review samples is skipped; no relationship is discovered: the flow then rests on Discover
  // relationships, undecided.
  await ui.click(page.getByTestId("source-setup-skip"), "Click Skip step");
  await expect(page.getByTestId("source-setup-stepper")).toHaveAttribute("data-active", "3", {
    timeout: 30000,
  });

  // The path taken is the manifest's, step for step and page for page.
  expect(ui.steps).toEqual(JSON.parse(harness("ui-steps", "--product", PRODUCT)));

  // Every form the manifest names answers with PostgreSQL's rows (exit 1 and the wrong answers
  // otherwise).
  expect(
    JSON.parse(
      harness(
        "ui-check",
        "--product",
        PRODUCT,
        "--base-url",
        FRESH_BACKEND_URL,
        "--port",
        String(DB_PORT),
      ),
    ),
  ).toEqual({
    wrong: [],
  });
});

test.describe("Hasura v2 CE's console", () => {
  // The coverage fixture names this worker's Provisa backend on every request (x-e2e-worker), for
  // the Vite dev server. Hasura's console is not served by it, and the header turns the console's
  // script loads from Hasura's CDN into cross-origin requests with a custom header, which the CDN
  // refuses at their preflight (run 51163815827). The console is loaded as a browser loads it.
  test.use({
    extraHTTPHeaders: {},
    // The console's own failed requests are logged by the browser as this generic line; each one is
    // named and held to the list below (refused), so none passes unread.
    allowedBrowserErrors: ["the server responded with a status of 400 (Bad Request)"],
  });

  test("Hasura v2 CE's console, started with only its metadata database, connects the source by URL and tracks both tables in the manifest's console steps, and they answer the forms", async ({
    page,
  }) => {
    test.setTimeout(900000);
    // What the console shows at each step, in the lane's log: the measure is read from it.
    const look = async (label: string): Promise<void> => {
      console.log(
        `[hasura console] ${label}: ${page.url()}\n${await page.locator("body").ariaSnapshot()}`,
      );
    };
    // The first-run notices, set aside as the Provisa test sets aside its tour offer: the
    // getting-started guide, fixed at the bottom right, and the version banner along the bottom
    // both lie over the Connect Database button at the lane's 1280x720 (run 51168180942). Each is
    // set aside by the key the console itself writes when the user closes it (Hasura's own e2e
    // specs hide the guide the same way).
    await page.addInitScript(() => {
      localStorage.setItem("console:showConsoleOnboarding", "false");
      localStorage.setItem("console:versionUpdateCheckLastClosed", "v2.51.9");
    });
    // Every request the console has refused, as status, method, path and the engine's error.
    const refused: string[] = [];
    page.on("response", async (response) => {
      if (response.status() < 400) return;
      const body = await response.text();
      console.log(`[hasura console] refused: ${response.status()} ${response.url()} ${body}`);
      const error = (JSON.parse(body) as { error: string }).error;
      refused.push(
        `${response.status()} ${response.request().method()} ${new URL(response.url()).pathname} ${error}`,
      );
    });
    const ui = new Recorder(page, () => null);
    const dataTab = page.locator('[data-test="data-tab-link"]');
    await ui.open(
      `${hasura.url}/console`,
      "Open the console at http://localhost:8080/console",
      '[data-test="data-tab-link"]',
    );
    await look("opened");

    // The source, from its URL: PostgreSQL is the connect page's default driver.
    await ui.click(dataTab, "Click Data");
    const connectExisting = page.getByTestId("connect-existing-button");
    await expect(connectExisting).toBeVisible({ timeout: 60000 });
    await look("data");
    await ui.click(connectExisting, "Click Connect Existing Database");
    const nameField = page.locator('input[name="name"]');
    await expect(nameField).toBeVisible({ timeout: 60000 });
    await look("connect form");
    await ui.click(nameField, "Click the Database name field");
    await ui.type(nameField, "default", "Type the database name default");
    await ui.pickOption(
      page.getByRole("radio", { name: "Database URL", exact: true }),
      "Pick Database URL under Connect Database via",
    );
    const urlField = page.locator('input[name="configuration.connectionInfo.databaseUrl.url"]');
    await ui.click(urlField, "Click the Database URL field");
    await ui.type(urlField, hasura.database_url, "Paste the URL");
    await ui.click(
      page.getByRole("button", { name: "Connect Database", exact: true }),
      "Click Connect Database",
    );
    await expect(page.getByText("Database added successfully!")).toBeVisible({ timeout: 120000 });
    await look("connected");

    // Both tables, tracked from the database's page.
    await ui.click(
      page
        .locator('div[role="button"]')
        .filter({ has: page.getByText("default", { exact: true }) })
        .first(),
      "Click the database default in the sidebar",
    );
    const untracked = page.getByTestId("trackable-resource-tabs");
    await expect(untracked.getByText("taxi_trips")).toBeVisible({ timeout: 120000 });
    await look("database");
    await ui.click(
      untracked.locator("thead").getByRole("checkbox").first(),
      "Tick every untracked table",
    );
    await ui.click(
      page.getByRole("button", { name: "Track Selected (2)", exact: true }),
      "Click Track Selected (2)",
    );
    await expect(page.getByText("2 tables tracked!")).toBeVisible({ timeout: 120000 });
    await look("tracked");
    // The one refusal the console may make on the way (run 51177595466): just after Connect
    // Database it reads the new source's tables (/v2/query, pg_run_sql) before its own copy of
    // the metadata holds the source, and the engine answers that the source does not exist yet.
    // Any other refusal fails here.
    expect(
      refused.filter((r) => r !== '400 POST /v2/query source with name "default" does not exist'),
    ).toEqual([]);

    // The path taken is the manifest's, step for step.
    expect(ui.steps).toEqual(JSON.parse(harness("ui-steps", "--product", HASURA_PRODUCT)));

    // Every form the manifest names answers with PostgreSQL's rows.
    expect(
      JSON.parse(
        harness(
          "ui-check",
          "--product",
          HASURA_PRODUCT,
          "--base-url",
          hasura.url,
          "--port",
          String(DB_PORT),
        ),
      ),
    ).toEqual({
      wrong: [],
    });
  });
});
