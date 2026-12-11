// Copyright (c) 2026 Kenneth Stott
// Canary: 85bfd4b0-2d59-4ed6-b41a-e66ae15eb2c4
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2396, claim 4 (setup ease): Provisa's admin-UI path to the setup-effort bench's API, counted
// the way Hasura's console path is. The bench PostgreSQL with the TLC trips comes up in a container
// of this spec's own; then, in the browser only, the source is registered, the two tables published,
// aggregates turned on, the relationship added, the restricted role and its row rule added. Every
// click, typed field and pick goes through one recorder, and the recorded path must equal the console
// steps of demo/named/perf/bench/setup-effort/provisa-ui/steps.yaml, page for page: a UI that takes a
// step the manifest does not list fails here, and the report's Provisa UI row is that manifest's
// tally. The five forms are then asked of the backend the UI configured, and each must give the rows
// PostgreSQL gives (setup_effort.py ui-check, the harness every product is checked with).

import { execFileSync } from "node:child_process";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

import type { Locator, Page } from "@playwright/test";
import { test, expect, BACKEND_URL } from "./coverage";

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

  /** The browser's reload of the page at `url`, a step the user has to take. The address is
   * given rather than read from the bar: after a source's save the bar sometimes still carries
   * ?new=<type> (issue #401), and reloading that opens an empty create form instead. */
  async reload(url: string, action: string): Promise<void> {
    this.record(action, "click");
    await this.page.goto(url);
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

test("the admin UI sets up the bench API in the manifest's console steps, and it answers every form", async ({
  page,
}) => {
  test.setTimeout(900000);
  await page.addInitScript(() => localStorage.setItem("provisa_tour_seen", "true"));
  const ui = new Recorder(page);
  const panel = page.getByRole("complementary");
  await ui.open("/", "Open the admin UI");
  await expect(page).toHaveURL(/\/sources/);

  // The domain the tables are published in: Admin, from the user menu.
  await ui.click(page.getByRole("button", { name: "anonymous" }), "Click the user menu");
  await ui.click(page.getByRole("menuitem", { name: "Admin" }), "Click Admin");
  await ui.click(page.getByRole("link", { name: "Domains", exact: true }).first(), "Click Domains");
  await ui.click(page.getByTestId("new-domain-open"), "Click Add Domain");
  await ui.type(page.getByTestId("new-domain-id"), "tlc", "Type the domain id tlc");
  await ui.click(page.getByTestId("new-domain-save"), "Click Save");
  await expect(page.getByTestId("domain-detail-tlc")).toBeVisible({ timeout: 30000 });

  // The restricted role, before the tables: a table's columns are registered visible to the roles
  // that exist then.
  await ui.click(page.getByRole("button", { name: "Security" }), "Click Security");
  await expect(page).toHaveURL(/\/security\/roles/);
  await ui.click(page.getByTestId("toggle-role-form"), "Click + Role");
  await ui.click(page.getByRole("menuitem", { name: "Role", exact: true }), "Click Role");
  await ui.type(page.getByTestId("role-id-input"), "card_analyst", "Type the role id card_analyst");
  await ui.type(
    page.getByTestId("role-description-input"),
    "Reads card-paid trips only.",
    "Type the description",
  );
  await panel.getByRole("textbox", { name: /Domain Access/i }).click();
  await ui.pickOption(
    page.getByRole("option", { name: "tlc", exact: true }).first(),
    "Pick the domain tlc",
  );
  await page.keyboard.press("Escape");
  await ui.click(page.getByTestId("save-role"), "Click Save");
  await expect(page).toHaveURL(/role=card_analyst/, { timeout: 30000 });
  // The create form has no capabilities: they are set in the role's detail, after the first save.
  await panel.getByRole("textbox", { name: "Capabilities" }).click();
  await ui.pickOption(
    page.getByRole("option", { name: /^usage/ }).first(),
    "Pick the capability usage",
  );
  await page.keyboard.press("Escape");
  await ui.click(panel.getByRole("button", { name: "Save" }), "Click Save");
  await expect(page.getByRole("row").filter({ hasText: "card_analyst" }).first()).toContainText(
    "usage",
    {
      timeout: 30000,
    },
  );

  // The source, and its two tables from its setup flow.
  await ui.click(page.getByRole("button", { name: "Data" }), "Click Data");
  await expect(page).toHaveURL(/\/sources/);
  await ui.click(page.getByRole("button", { name: /\+ Source/i }), "Click + Source");
  await ui.pickOption(page.getByTestId("source-type-option-postgresql").first(), "Pick PostgreSQL");
  await ui.type(page.getByTestId("sources-id-input"), "tlc-pg", "Type the source id tlc-pg");
  const field = (label: RegExp) =>
    page.getByLabel(label).and(page.locator("input, select, textarea"));
  await ui.type(field(/^Host/), db.host, "Type the host");
  // The port is typed only because the bench database is not on 5432.
  await ui.type(field(/^Port/), String(db.port), "Type the port");
  await ui.type(field(/^Username/), db.user, "Type the username");
  await ui.type(field(/^Password/), db.password, "Type the password");
  await ui.type(field(/^Database/), db.database, "Type the database");
  await ui.click(page.getByTestId("sources-submit"), "Click Save");
  await expect(page.getByTestId("source-setup-register-step")).toBeVisible({ timeout: 60000 });
  // The Register step does not offer the domain added in this session (issue #400): the user
  // reloads and opens the step again.
  await expect(
    page.getByTestId("register-table-domain-select").locator('option[value="tlc"]'),
  ).toHaveCount(0);
  await ui.reload("/sources?expanded=tlc-pg", "Reload the page");
  await ui.click(panel.getByRole("button", { name: "2 Register tables" }), "Click Register tables");
  await expect(page.getByTestId("source-setup-register-step")).toBeVisible({ timeout: 60000 });
  await ui.select(page.getByTestId("register-table-domain-select"), "tlc", "Pick the domain tlc");
  await ui.click(
    page.getByRole("button", { name: "Register 2 tables" }),
    "Click Register 2 tables",
  );
  await expect(page.getByRole("button", { name: "Reviewed data" })).toBeVisible({
    timeout: 120000,
  });

  // Aggregates on taxi_trips: off at registration, set in the table's editor.
  await ui.click(page.getByRole("link", { name: "Tables", exact: true }), "Click Tables");
  // The Domains menu does not hold the domain that got its first table in this session, so its
  // tables are not listed until a reload (issue #402).
  await ui.reload("/tables", "Reload the page");
  await ui.type(
    page.getByPlaceholder(/Filter by source, domain, or table/),
    "taxi_trips",
    "Type taxi_trips in the filter",
  );
  const row = page.locator("tr").filter({ hasText: "taxi_trips" }).first();
  await ui.click(row.locator("td:not(.list-select)").first(), "Click taxi_trips");
  await ui.click(page.getByTestId("table-read-view-edit").first(), "Click Edit");
  await ui.click(page.getByRole("tab", { name: "API" }), "Click the API tab");
  await ui.click(page.getByLabel(/Enable Aggregates/i), "Tick Enable Aggregates");
  await ui.click(panel.getByRole("button", { name: "Save" }), "Click Save");
  await expect(page.getByTestId("table-read-view-edit").first()).toBeVisible({ timeout: 60000 });

  // The zone-to-trips relationship: the tables declare no foreign key, so nothing is discovered.
  await ui.click(
    page.getByRole("link", { name: "Relationships", exact: true }),
    "Click Relationships",
  );
  await ui.click(page.getByTestId("rels-add-toggle"), "Click + Relationship");
  await ui.type(page.getByTestId("rel-form-id"), "zone-trips", "Type the id zone-trips");
  await ui.pickFrom(
    page.getByTestId("rel-form-source-table"),
    "taxi_zones",
    "Pick the source table taxi_zones",
  );
  await ui.pickFrom(
    page.getByTestId("rel-form-source-column"),
    "location_id",
    "Pick the source column location_id",
  );
  await ui.pickFrom(
    page.getByTestId("rel-form-target-table"),
    "taxi_trips",
    "Pick the target table taxi_trips",
  );
  await ui.pickFrom(
    page.getByTestId("rel-form-target-column"),
    "pickup_zone_id",
    "Pick the target column pickup_zone_id",
  );
  await ui.pickFrom(
    page.getByTestId("rel-form-cardinality"),
    "one-to-many",
    "Pick the cardinality one-to-many",
  );
  await ui.click(page.getByTestId("rel-form-save"), "Click Save");
  await expect(page).toHaveURL(/relationship=zone-trips/, { timeout: 30000 });

  // The row rule.
  await ui.click(page.getByRole("button", { name: "Security" }), "Click Security");
  await ui.click(page.getByRole("link", { name: "RLS Rules", exact: true }), "Click RLS Rules");
  await ui.click(page.getByTestId("toggle-rule-form"), "Click + RLS");
  await ui.pickFrom(
    panel.getByRole("textbox", { name: "Table" }),
    "taxi_trips",
    "Pick the table taxi_trips",
  );
  await ui.pickFrom(
    page.getByTestId("rule-role-select"),
    "card_analyst",
    "Pick the role card_analyst",
  );
  await ui.type(
    panel.getByLabel(/Filter expression/i),
    "payment_type = 1",
    "Type the filter payment_type = 1",
  );
  await ui.type(
    page.getByTestId("rule-description"),
    "Card-paid trips only.",
    "Type the description",
  );
  await ui.click(page.getByTestId("save-rule"), "Click Save");
  await expect(
    page
      .getByRole("row")
      .filter({ hasText: "card_analyst" })
      .filter({ hasText: "payment_type = 1" }),
  ).toHaveCount(1, { timeout: 30000 });

  // The path taken is the manifest's, step for step and page for page.
  expect(ui.steps).toEqual(JSON.parse(harness("ui-steps", "--product", PRODUCT)));

  // Every form answers with PostgreSQL's rows (exit 1 and the wrong answers otherwise).
  expect(
    JSON.parse(
      harness(
        "ui-check",
        "--product",
        PRODUCT,
        "--base-url",
        BACKEND_URL,
        "--port",
        String(DB_PORT),
      ),
    ),
  ).toEqual({
    wrong: [],
  });
});
