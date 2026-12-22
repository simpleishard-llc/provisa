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

import { execFileSync } from "node:child_process";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

import type { Locator, Page } from "@playwright/test";
import { test, expect, FRESH_BACKEND_URL, routeUiToFreshBackend } from "./coverage";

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
const DB_PORT = 35891;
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

/** Every action a user takes in the browser, with the page it is taken on. */
class Recorder {
  readonly steps: ConsoleStep[] = [];
  constructor(private readonly page: Page) {}

  private record(action: string, input: ConsoleStep["input"]): void {
    const first = new URL(this.page.url()).pathname.split("/")[1] ?? "";
    this.steps.push({ action, input, page: `/${first}` });
  }

  /** Opening the UI's address: recorded on the page it lands on. */
  async open(url: string, action: string): Promise<void> {
    await this.page.goto(url);
    await this.page.waitForSelector(".page-header", { timeout: 60000 });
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

// An action whose target never appears fails in half a minute, not at the test's end.
test.use({ actionTimeout: 30000, screenshot: "only-on-failure" });

test.beforeAll(() => {
  test.setTimeout(600000);
  // docker rm -f: a container left by an interrupted run is removed, and no container is no error.
  harness("ui-db-down", "--name", DB_NAME);
  db = JSON.parse(
    harness("ui-db-up", "--name", DB_NAME, "--port", String(DB_PORT), "--cache-dir", TLC_CACHE),
  );
});

test.afterAll(() => {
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
