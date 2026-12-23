// Copyright (c) 2026 Kenneth Stott
// Canary: 4427b2a0-92ff-43ed-bc01-1e09f2c37099
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { execFileSync } from "node:child_process";
import * as path from "node:path";
import { fileURLToPath } from "node:url";

import { test, expect, BACKEND_URL } from "./coverage";
import {
  expectRegisteredLive,
  clickHeadAction,
  headActionOffered,
} from "./source-to-query-helpers";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../..");
const PYTHON = path.join(ROOT, ".venv", "bin", "python");
// The pet-store-sqlite source's file (config/provisa-install.yaml: ${PROVISA_DEMO_DIR:-./demo/files},
// resolved from the repo root the backend runs in).
const PET_STORE_DB = path.join(
  process.env.PROVISA_DEMO_DIR ?? path.join(ROOT, "demo/files"),
  "pet_store.sqlite",
);

// The source changes underneath Provisa, as a source does: written in the source's own file, not
// through Provisa. Through Provisa the UPDATE is refused — no role holds a write grant on pets
// (REQ-2074: the demo config grants none).
function setPetPrice(price: number) {
  execFileSync(PYTHON, [
    "-c",
    "import sqlite3, sys\n" +
      "con = sqlite3.connect(sys.argv[1])\n" +
      "with con:\n" +
      "    n = con.execute('UPDATE pets SET price = ? WHERE id = 1', (float(sys.argv[2]),)).rowcount\n" +
      "con.close()\n" +
      "assert n == 1, n\n",
    PET_STORE_DB,
    String(price),
  ]);
}

// REQ-966/158/133: a genuine end-to-end DAG cascade — a source-table state change propagates through
// a two-level chain of materialized views, verified via the running app's own SQL/table-admin surfaces
// rather than the internal event-loop harness (tests/mvmvp/*_integration.py cover that boundary; this
// spec covers the user-observable outcome: pet_store.pets -> views.e2e_mv_a -> views.e2e_mv_b).
//
// The SQL Explorer's Run button wraps every query as a read-only SELECT subquery (SqlPage.tsx), so it
// cannot execute the UPDATE that mutates the source, and there is no UI control that forces an
// immediate MV refresh (only a 300s+ TTL poll). Both gaps are bridged with direct calls to the same
// backend endpoints the UI itself uses: POST /data/sql for the raw UPDATE/SELECT, POST /admin/graphql
// for the refreshMv mutation the admin schema already exposes.

const A = "e2e_mv_a";
const B = "e2e_mv_b";

async function runSql(api: import("@playwright/test").APIRequestContext, sql: string) {
  // Use BACKEND_URL directly (not Vite proxy) — page.request resolves localhost to ::1 but
  // the API server listens on all interfaces; the Vite proxy on port 3901 is IPv4-only.
  // REQ-273: the statement runs as the request's acting role (org_admin); the body names none.
  const resp = await api.post(`${BACKEND_URL}/data/sql`, { data: { sql } });
  expect(resp.ok(), await resp.text()).toBeTruthy();
  const json = await resp.json();
  return json.data.sql as Record<string, unknown>[];
}

async function refreshMv(api: import("@playwright/test").APIRequestContext, tableName: string) {
  const resp = await api.post(`${BACKEND_URL}/admin/graphql`, {
    data: {
      query: "mutation($mvId: String!) { refreshMv(mvId: $mvId) { success message } }",
      variables: { mvId: `view-views.${tableName}` },
    },
  });
  const json = await resp.json();
  expect(json.data?.refreshMv?.success, JSON.stringify(json)).toBeTruthy();
}

async function typeSql(page: import("@playwright/test").Page, sql: string) {
  const editor = page.locator(".cm-content").first();
  await editor.click();
  // ControlOrMeta, not Meta: CodeMirror's select-all is bound to Mod-a, which is Cmd on macOS and
  // Ctrl everywhere else. Pressing Meta on the Linux CI runners selects nothing, so the Backspace
  // below deletes a single character and the new statement is typed onto the tail of the old one —
  // which is how `SELECT id, name, price FROM views.e2e_mv_a` reached the backend appended to the
  // previous query and came back as a 400 parse error. Harmless on the first call (empty editor),
  // so only the second createView in a test ever showed it.
  await page.keyboard.press("ControlOrMeta+a");
  await page.keyboard.press("Backspace");
  await page.keyboard.type(sql);
  // Typing a table name opens CodeMirror's completion popup; leaving it open lets a subsequent
  // Enter/click accept a completion and rewrite the statement. Escape closes it, and the editor
  // must hold exactly what was asked for before anything runs it.
  await page.keyboard.press("Escape");
  await expect(editor).toHaveText(sql.replace(/\s+/g, " ").trim(), { useInnerText: true });
}

async function runAs(page: import("@playwright/test").Page, role: string) {
  // The explorer's picker is the acting role for the run (REQ-273). Under the app-wide "Role:
  // All" it seeds to the whole set, which the server acts on as its first role by id -- analyst
  // here, whose visibility refuses pets.price with V003. The view is created as org_admin.
  const picker = page.getByTestId("sql-role");
  if ((await picker.inputValue()) === role) return;
  await picker.click();
  await page.getByRole("option", { name: role, exact: true }).click();
  await expect(picker).toHaveValue(role);
}

async function createView(page: import("@playwright/test").Page, sql: string, alias: string) {
  await runAs(page, "org_admin");
  await typeSql(page, sql);
  const runResp = page.waitForResponse(
    (r) => r.url().includes("/data/sql") && r.request().method() === "POST",
  );
  await page.getByTestId("sql-run").click();
  await runResp;
  // 60s: concurrent Trino catalog init (sharepoint/splunk/neo4j-export) can block the
  // backend's event loop for ~170s; 60s gives headroom beyond typical SQL query latency.
  await expect(page.getByTestId("download-csv-btn")).toBeVisible({ timeout: 60000 });

  await page.getByTestId("sql-open-view-modal").click();
  // data-testid="view-modal" sits on Mantine's Modal.Root, which is a zero-height wrapper (its
  // content is fixed-positioned/portaled) — assert on the actual field instead of the wrapper.
  await expect(page.getByTestId("view-alias-input")).toBeVisible({ timeout: 30000 });
  await page.getByTestId("view-alias-input").fill(alias);
  await page.getByTestId("view-domain-select").click();
  await page
    .getByRole("option", { name: /pet-store/i })
    .first()
    .click();
  await page.getByTestId("save-view-button").click();
  // REQ-2109: the view's settings follow on the Views page, in the editor's sections; Save there
  // registers it. The save blocks server-side on a full schema rebuild and MV activation (see the
  // timeout note above); on the 2-core runner with four workers that has taken over 30s.
  await page.getByTestId("table-edit-save").click();
  await expect(page.getByTestId("tables-split-title")).toHaveText(alias, { timeout: 120000 });
  // REQ-1921: saved through the admin, the view starts as draft; released, it is read and built.
  expect(await expectRegisteredLive(page, { tableName: alias })).toBe(1);
}

async function materialize(page: import("@playwright/test").Page, tableName: string) {
  await page.goto("/tables");
  await page.waitForSelector(".page-header", { timeout: 15000 });
  // Separate "createView never registered it" from "the row did not render": the row locator alone
  // reports both as the same timeout. Assert the registration server-side first, against the same
  // backend the page is routed to.
  const reg = await page.request.post(`${BACKEND_URL}/admin/graphql`, {
    data: { query: "{ tables { tableName } }" },
  });
  const names = ((await reg.json()).data?.tables ?? []).map(
    (t: { tableName: string }) => t.tableName,
  );
  expect(names, `${tableName} is not registered; createView did not persist it`).toContain(
    tableName,
  );

  const row = page.locator("tr").filter({ hasText: tableName }).first();
  // The row appears only once the tables query resolves; that query returns every registered table
  // with its full column list (~200 KB) and takes several seconds under a full-parallel run, so a
  // 10 s budget times out on the query rather than on a genuinely missing row.
  await row.waitFor({ timeout: 60000 });
  await row.click();
  const editBtn = page.getByTestId("table-read-view-edit");
  await clickHeadAction(editBtn, 5000);
  // A schema-version advance makes apolloClient.ts re-fetch every active query, delaying the
  // form render by up to 15s; 30s allows headroom. Materialization is on the Load and timeliness
  // tab.
  await page.getByTestId("table-section-load").click({ timeout: 30000 });

  // Mantine's Checkbox renders <input> and <label> as siblings (label uses a `for` attribute rather
  // than wrapping the input), so getByLabel — which resolves that association — is required here;
  // a `label`-then-descendant-`input` locator never matches.
  const matCheckbox = page.getByRole("checkbox", { name: "Materialized View" });
  await matCheckbox.waitFor({ timeout: 30000 });
  if (!(await matCheckbox.isChecked())) await matCheckbox.check();

  await page.getByRole("button", { name: /save/i }).first().click();
  // handleSaveEdit fires several sequential admin mutations before closing the edit view; a fixed
  // timeout races them against the next helper's page.goto (which aborts them mid-flight and trips
  // the uncaught-browser-error check). Wait for the read view's edit button to reappear instead —
  // it only renders once editingTable is cleared, i.e. after the whole save chain has resolved.
  // 60s: the chain's mutations + refetches were measured too tight at 30s on the 2-core CI runner.
  await headActionOffered(editBtn, 60000);
}

async function deleteTable(page: import("@playwright/test").Page, tableName: string) {
  await page.goto("/tables");
  await page.waitForSelector(".page-header", { timeout: 15000 });
  const row = page.locator("tr").filter({ hasText: tableName }).first();
  // Reading count() before the tables query resolves reports 0 and silently skips the cleanup,
  // leaking the registration into later specs. Wait for the list to render first — the seeded
  // tables guarantee at least one body row — so a 0 here means genuinely absent.
  await page.locator("tbody tr").first().waitFor({ timeout: 60000 });
  if ((await row.count()) === 0) return;
  await row.click();
  page.once("dialog", (d) => d.accept());
  const delBtn = page.getByTestId("table-read-view-delete");
  if ((await delBtn.count()) > 0) {
    await clickHeadAction(delBtn);
    await page.waitForTimeout(500);
  }
}

// This test writes to a shared DuckDB materialization file (single-writer by design — see
// playwright.config.ts:33) and to the shared pet_store.pets row id=1. Two concurrent workers
// deadlock/crash the backend via simultaneous DuckDB writes. Use test.describe.serial so
// --repeat-each=N runs copies sequentially in one worker rather than in parallel across workers.
test.describe.serial("dag-cascade", () => {
  // Restore the shared pet_store.pets row in afterEach, not in the body's `finally`: a test that
  // exceeds its timeout has its browser context torn down before `finally` runs its page calls,
  // and a row left at 999.99 fails the retry's 380.00 baseline for a reason that has nothing to do
  // with the cascade. The restore writes the source file, so it needs no browser context.
  test.afterEach(() => {
    setPetPrice(380.0);
  });

  test("source state change propagates through a two-level materialized-view DAG", async ({
    page,
  }) => {
    // The steps below carry their own budgets — two createView flows (60 s + 30 s + 30 s each) and
    // two materialize flows (60 s + 30 s + 30 s + 60 s each) — which already sum past 150 s before a
    // single MV refresh runs. The run that timed out was inside those allowances, not stuck.
    test.setTimeout(600000);

    // In demo mode, a fresh browser context auto-starts the guided tour on first navigation, which
    // hijacks the route to its own first stop (/sources) regardless of where the test navigated.
    // Seeding the "seen" flag before the first goto suppresses that so the requested route sticks.
    await page.addInitScript(() => localStorage.setItem("provisa_tour_seen", "true"));

    try {
      // Build source -> views.e2e_mv_a -> views.e2e_mv_b via the real SQL Explorer + Create View flow.
      await page.goto("/sql");
      await page.waitForSelector(".cm-content", { timeout: 15000 });
      await createView(page, "SELECT id, name, price FROM pet_store.pets WHERE id = 1", A);

      // A view's settings are saved on the Views page (REQ-2109): the next one starts in the
      // SQL Explorer again.
      await page.goto("/sql");
      await page.waitForSelector(".cm-content", { timeout: 15000 });
      await createView(page, `SELECT id, name, price FROM views.${A}`, B);

      // Turn both views into materialized views via the Tables admin surface (real UI toggle).
      await materialize(page, A);
      await materialize(page, B);

      // views.e2e_mv_a's activation synchronously populated it from pets.id=1 (price 380.00); force
      // e2e_mv_b to (re)materialize from it now so both levels start from a known baseline.
      await refreshMv(page.request, B);
      let rows = await runSql(page.request, `SELECT price FROM views.${B} WHERE id = 1`);
      expect(Number(rows[0].price)).toBeCloseTo(380.0, 2);

      // Change the source itself (setPetPrice) and confirm Provisa reads the change.
      setPetPrice(999.99);
      const updated = await runSql(page.request, "SELECT price FROM pet_store.pets WHERE id = 1");
      expect(Number(updated[0].price)).toBeCloseTo(999.99, 2);

      // Force the cascade rather than waiting on the default 300s TTL poll: refresh level 1, then level
      // 2 — mirroring the order the real change-signal loop would apply the ripple in.
      await refreshMv(page.request, A);
      await refreshMv(page.request, B);

      rows = await runSql(page.request, `SELECT price FROM views.${B} WHERE id = 1`);
      expect(Number(rows[0].price)).toBeCloseTo(999.99, 2); // the change reached level 2
    } finally {
      // Best-effort cleanup so repeated runs don't accumulate views. The shared demo row is restored
      // in afterEach instead — see there.
      await deleteTable(page, B).catch(() => {});
      await deleteTable(page, A).catch(() => {});
    }
  });
});
