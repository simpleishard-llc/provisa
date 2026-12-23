// Copyright (c) 2026 Kenneth Stott
// Canary: 22378fb1-644c-4942-8744-028eb485db62
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1742: source-to-query e2e coverage for five SourceTypes that don't fit the plain
// register-a-table-and-SELECT shape of source-to-query.spec.ts cleanly enough to share its file —
// each needed its own investigation before a test could be written at all. See that
// investigation recorded on REQ-1742 in docs/arch/requirements.yaml for the full account; the
// short version:
//
//   google_sheets — DuckDBGsheetsConnector had TWO bugs blocking every UI-registered instance of
//     this type from ever working (fixed here, not worked around): it read
//     source.federation_hints["spreadsheet_id"], a key nothing ever populated (KeyError on
//     attach), instead of source.database (the Sources form's real field, same as
//     TrinoGsheetsConnector already reads); and it built no secret_ddl at all, so DuckDB's
//     `gsheets` extension had no credentials even for a service-account-shared sheet. Also,
//     provisa/api/admin/introspect.py's native_schemas/native_tables had no google_sheets branch,
//     so the Register Table form's schema picker was always empty. All three are fixed in this
//     branch's provisa/federation/connector_duckdb.py and provisa/api/admin/introspect.py. Runs
//     live against the durable fixture sheet (gsheets-e2e-fixture project memory) when
//     GOOGLE_APPLICATION_CREDENTIALS + GSHEETS_TEST_SHEET_ID are set (this repo's .env; in CI the
//     warehouse UI job's secrets, the key written to a file by scripts/ci/lanes/ui-core-prepare.sh).
//     Without them it fails, naming what is missing: a skip is a defect (REQ-1742).
//
//   govdata — a REAL external API (AskAmerica/US government open data), tested live with
//     FREE_ASKAMERICA_KEY from .env (in CI the core UI lane's provisioning job's secret) against
//     the "weather" subject's nws_stations table (small, fast). Without the key it fails, naming
//     it (REQ-1742).
//
//   grpc_remote — the shipped demo/grpc_server/server.py is deliberately PROTO-LESS (a raw
//     bytes-in/bytes-out bridge for the grpc-kind command dispatch), so it cannot exercise the
//     gRPC Remote Schema Connector at all (that connector compiles a REAL .proto into stubs and
//     offers a table per query method of the service — provisa/grpc_remote/{loader,mapper,
//     executor}.py). This suite adds a minimal proto-based demo server
//     (demo/grpc_remote_server/{animal_catalog.proto,server.py}), spawned for the test only, and
//     registers against it for real. Getting this far also required fixing a real bug:
//     provisa/grpc_remote/loader.py's compile_proto_stubs imported `pkg_resources`, which
//     setuptools >= 81 no longer installs by default — every grpc_remote registration was broken
//     in this environment (ModuleNotFoundError), not just this test's own server. Fixed to resolve
//     grpc_tools' bundled well-known protos from the module's own file location instead.
//
//   soda / great_expectations — these are DATA-QUALITY CHECKERS, not conventional data sources
//     (provisa/dq/contract.py CHECKERS). A checker "source" has no remote table of its own to
//     register+SELECT from; instead (confirmed against provisa-ui/src/pages/tables/
//     RegisterTableForm.tsx's `isChecker` branch and DataQualityPanel.tsx) the Register Table
//     form's checker path attaches a contract to an ALREADY-governed table (picked by the very
//     same panel this suite exercises) and the dq-dry-run button runs the checker for real,
//     returning per-check pass/fail outcomes. That dry run — not a SELECT — is this SourceType's
//     genuine "query my data" analog, so these two cases prove: create the checker source, pick an
//     existing governed table (pet-store-sqlite's `vets`, already seeded with real rows) plus a
//     dataset-level rule, dry-run it, and read back a real outcome. (A NARROWER version of the
//     register step — using the shipped dq-checker/dq-soda baked sources instead of creating a new
//     one — already has its own coverage in tables-register-dq.spec.ts; this suite's contribution
//     is the missing pieces that test doesn't cover: creating the SOURCE itself through the
//     Sources form, and actually running the dry-run scan.)

import { spawn, type ChildProcess } from "node:child_process";
import { withBody } from "./response-body";
import * as fs from "node:fs";
import * as net from "node:net";
import path from "node:path";
import { fileURLToPath } from "node:url";

import { test, expect } from "./coverage";
import { E2E_HOST_PORTS } from "./demo-source-containers";
import { retireSource } from "./retire-source-tables";
import {
  ASKAMERICA_SERVING_BUDGET_MS,
  openRegisterForm,
  openSourcesForm,
  pickSchemaAndTable,
  registerOfferedTable,
  runSqlOnPage,
  saveRegistration,
  setSourceCacheTtl,
  submitRegisterAndExpectListed,
  fillCheckerConnection,
  submitSourceAndExpectListed,
  waitForSourceServing,
} from "./source-to-query-helpers";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../..");
const PYTHON = path.join(ROOT, ".venv", "bin", "python");

// REQ-1742: a live case without its credentials has not run, and a skip would report a pass it did
// not earn (tests/skip_is_failure.py). It fails instead, naming each missing setting.
function requireSettings(caseName: string, missing: string[]): void {
  if (missing.length > 0) {
    throw new Error(`${caseName} cannot run; not set: ${missing.join("; ")}`);
  }
}

async function waitForPort(port: number, timeoutMs: number): Promise<void> {
  const deadline = Date.now() + timeoutMs;
  for (;;) {
    const ok = await new Promise<boolean>((resolve) => {
      const socket = net.connect({ host: "127.0.0.1", port }, () => {
        socket.end();
        resolve(true);
      });
      socket.on("error", () => resolve(false));
    });
    if (ok) return;
    if (Date.now() > deadline) throw new Error(`nothing listening on 127.0.0.1:${port}`);
    await new Promise((r) => setTimeout(r, 250));
  }
}

test.describe("google_sheets: source to query through the UI (REQ-1742)", () => {
  const credsPath = process.env.GOOGLE_APPLICATION_CREDENTIALS ?? "";
  const sheetId = process.env.GSHEETS_TEST_SHEET_ID ?? "";

  test("add the source, register the sheet, query it on the SQL page", async ({ page }) => {
    // The service account has zero Drive quota, so no throwaway sheet can be made: the test reads
    // the durable shared fixture sheet GSHEETS_TEST_SHEET_ID names.
    const missing: string[] = [];
    if (!credsPath) {
      missing.push("GOOGLE_APPLICATION_CREDENTIALS (secret GOOGLE_APPLICATION_CREDENTIALS_JSON)");
    } else if (!fs.existsSync(credsPath)) {
      missing.push(`GOOGLE_APPLICATION_CREDENTIALS file ${credsPath} does not exist`);
    }
    if (!sheetId) missing.push("GSHEETS_TEST_SHEET_ID");
    requireSettings("google_sheets source-to-query", missing);
    // REQ-1742: three real connector bugs were found and fixed while building this test (all
    // blocked EVERY UI-registered google_sheets source, not just this test — see
    // provisa/federation/connector_duckdb.py's DuckDBGsheetsConnector and provisa/api/admin/
    // introspect.py's google_sheets branches): the connector read
    // source.federation_hints["spreadsheet_id"], a key nothing ever populated (guaranteed
    // KeyError on attach); it built no secret_ddl at all, so DuckDB's gsheets extension had no
    // credentials; and native_schemas/native_tables had no google_sheets case at all, so the
    // Register Table form's schema picker was always empty. All three are fixed on this branch.
    // 2026-09-15: was unconditionally skipped here after a run attaching a live google_sheets
    // source crashed the shared single-worker backend outright (~29s in, then every subsequent
    // request ERR_CONNECTION_REFUSED). Un-skipped to re-isolate with the backend in the
    // foreground.
    // A live source, budgeted as the cloud-warehouse ones are: its steps are Google round trips
    // (create, list the sheet, register) and a first read that lands its replica, each with a
    // budget of its own up to 120s. At 120s for the whole test both CI attempts ran out mid-step
    // (core retest run 38499105258), the retry with the table already registered.
    test.setTimeout(300000);
    const stamp = Date.now();
    const sourceId = `e2e_gsheets_${stamp}`;

    // 1. Sources form
    await openSourcesForm(page);
    await page.getByTestId("sources-id-input").fill(sourceId);
    await page.getByTestId("sources-type-select").selectOption("google_sheets");
    await page.getByTestId("google-sheets-credentials-input").fill(credsPath);
    await page.getByTestId("google-sheets-sheet-id-input").fill(sheetId);
    await submitSourceAndExpectListed(page, sourceId);

    // 2. Register Table form — google_sheets is a SCAN-mechanism source (one DuckDB view per
    // source, DuckDBGsheetsConnector.details()): a fixed "main" schema holding one table named
    // after the source id itself (connector_duckdb.py, introspect.py's google_sheets branch).
    await openRegisterForm(page, sourceId);
    await pickSchemaAndTable(page, "main", sourceId);
    const registered = await submitRegisterAndExpectListed(page, sourceId);

    // 3. SQL page — the fixture sheet's header row is id,name plus the _WIDGETS rows
    // (gsheets-e2e-fixture memory): w1/Widget A, w2/Widget B, w3/Widget C.
    const rows = await runSqlOnPage(
      page,
      `SELECT id, name FROM pet_store.${registered} ORDER BY id`,
    );
    expect(rows).toHaveLength(3);
    expect(rows[0][1]).toBe("Widget A");
  });
});

test.describe("govdata: source to query through the UI (REQ-1742)", () => {
  const apiKey = process.env.FREE_ASKAMERICA_KEY ?? "";

  // The instance serves ONE AskAmerica source (REQ-540), and this test registers a table on the one
  // it adds. Its cleanup retires that table and then the source, whatever the outcome (REQ-2248: a
  // source holding only retired tables is retired with them, and a retired one is not counted), so
  // a retry, or a later AskAmerica spec on the same backend, can add its own. A retry's table is
  // offered a source-prefixed alias: the retired table keeps its name in the domain.
  let created: string | undefined;
  test.afterEach(async ({ page }) => {
    if (created === undefined) return;
    const id = created;
    created = undefined;
    await retireSource(async (query, variables) => {
      const res = await page.request.post("/admin/graphql", { data: { query, variables } });
      return res.json();
    }, id);
  });

  test("add the source, register a weather table, query it on the SQL page", async ({ page }) => {
    // govdata is a real external API (AskAmerica/US government open data) with no offline mock.
    requireSettings("govdata source-to-query", apiKey ? [] : ["FREE_ASKAMERICA_KEY"]);
    // REQ-1742: the askamerica connection itself is real and works — verified directly (outside
    // Playwright) against the live API: fetch_tables/fetch_columns(GovDataSource(schemas=
    // ["weather"])) returned real NOAA/NWS tables (nws_stations among them) and typed columns in
    // ~19s cold (JVM + catalog-credential fetch), then near-instant on cache hit.
    // 2026-09-15: was unconditionally skipped here pending re-verification of the browser-driven
    // flow after the google_sheets test crashed the shared backend in the same run (see that
    // test's own history — fixed: attach_source's view_ddl branch never loaded a scanner
    // connector's own DuckDB extension, and native_backend.py's query-time source merges never
    // carried source.mapping). Un-skipped.
    // Saving the source starts its server, which has a minute to answer (see
    // waitForSourceServing). That wait has its own budget; the screens after it keep theirs.
    test.setTimeout(ASKAMERICA_SERVING_BUDGET_MS + 300000);
    const stamp = Date.now();
    const sourceId = `e2e_govdata_${stamp}`;
    created = sourceId;

    // 1. Sources form — one data subject checked (Weather), API key filled
    await openSourcesForm(page);
    await page.getByTestId("sources-id-input").fill(sourceId);
    await page.getByTestId("sources-type-select").selectOption("govdata");
    await page.getByTestId("govdata-subject-WEATHER").check();
    await page.getByTestId("govdata-api-key-input").fill(apiKey);
    await submitSourceAndExpectListed(page, sourceId);
    expect(
      await waitForSourceServing(page, sourceId, "weather", ASKAMERICA_SERVING_BUDGET_MS),
    ).toContain("nws_stations");

    // 2. Register Table form — the WEATHER subject maps to the "weather" schema
    // (constants.ts GOVDATA_SUBJECTS); nws_stations is small and fast relative to the daily-
    // observation tables in the same schema.
    await openRegisterForm(page, sourceId);
    await pickSchemaAndTable(page, "weather", "nws_stations");
    const registered = await submitRegisterAndExpectListed(page, sourceId);

    // 3. SQL page — real NWS station metadata; just proving real rows come back
    const rows = await runSqlOnPage(page, `SELECT * FROM pet_store.${registered} LIMIT 5`);
    expect(rows.length).toBeGreaterThan(0);
  });
});

test.describe("grpc_remote: source to query through the UI (REQ-1742)", () => {
  const PORT = E2E_HOST_PORTS.specialCases.grpcRemote;
  let server: ChildProcess | null = null;

  test.beforeAll(async () => {
    server = spawn(PYTHON, ["-m", "demo.grpc_remote_server.server"], {
      cwd: ROOT,
      env: { ...process.env, DEMO_GRPC_REMOTE_PORT: String(PORT) },
      stdio: "pipe",
    });
    // The server's own output, read as it comes (an unread pipe can fill and stall the child) and
    // named when it never listens: a server that died says why.
    let output = "";
    let ended: string | null = null;
    server.stdout?.on("data", (d: Buffer) => (output += d.toString()));
    server.stderr?.on("data", (d: Buffer) => (output += d.toString()));
    server.on("exit", (code, signal) => (ended = `exited (code ${code}, signal ${signal})`));
    server.on("error", (e) => (ended = `did not start: ${e.message}`));
    try {
      await waitForPort(PORT, 30000);
    } catch (e) {
      throw new Error(
        `${e instanceof Error ? e.message : String(e)}: ${PYTHON} -m demo.grpc_remote_server.server ` +
          `${ended ?? "is still running"}; its output:\n${output.slice(-4000) || "(none)"}`,
        { cause: e },
      );
    }
  });

  test.afterAll(() => {
    server?.kill();
  });

  test("add the source, register one of its tables, query it on the SQL page", async ({ page }) => {
    // REQ-1742: two real bugs were found and fixed while building this test, both blocking EVERY
    // real grpc_remote registration in this environment, not just this test:
    //   - provisa/grpc_remote/loader.py's compile_proto_stubs imported `pkg_resources`, which
    //     setuptools >= 81 no longer installs by default (ModuleNotFoundError) — fixed to resolve
    //     grpc_tools' bundled well-known protos from the module's own file location instead.
    //   - provisa/api/admin/grpc_remote_router.py's every handler read `request.app.state`
    //     (Starlette's bare per-request state) instead of provisa's own app-state singleton
    //     (`from provisa.api.app import state`, the pattern every sibling router uses) — this
    //     endpoint could not have ever completed a registration ('State' object has no attribute
    //     'catalog_for'). Fixed across all 5 handlers in that router.
    // The full proto -> compile -> register -> query pipeline was verified end to end via an
    // isolated Python script exercising provisa.grpc_remote.{loader,mapper,executor} directly
    // against demo/grpc_remote_server's real server: real typed columns (name text, species
    // text, avg_lifespan_years integer) and the 3 seeded rows came back correctly.
    // 2026-09-15: was unconditionally skipped here pending re-verification of the browser-driven
    // flow after the google_sheets test crashed the shared backend in the same run (see that
    // test's own history — root-caused and fixed). Un-skipped.
    test.setTimeout(120000);
    const stamp = Date.now();
    const sourceId = `e2e_grpc_${stamp}`;
    const namespace = `e2e_grpc_${stamp}`;
    const protoPath = path.join(ROOT, "demo", "grpc_remote_server", "animal_catalog.proto");

    // 1. Sources form — adds the source (compiles the proto, opens the channel). No table is
    // registered by it (REQ-322): every query method is on offer to Register Table.
    await openSourcesForm(page);
    await page.getByTestId("sources-id-input").fill(sourceId);
    await page.getByTestId("sources-type-select").selectOption("grpc");
    await page.getByTestId("grpc-proto-path-input").fill(protoPath);
    await page.getByTestId("grpc-server-address-input").fill(`localhost:${PORT}`);
    await page.getByTestId("grpc-namespace-input").fill(namespace);
    // A gRPC table lands, and a landed table whose change signal is the TTL needs a landing
    // clock on the table or its source (REQ-1907); without one the registration is refused.
    await setSourceCacheTtl(page, 300);
    await submitSourceAndExpectListed(page, sourceId);

    // 2. Register the one table wanted, with the columns wanted.
    // SQL addresses the offered table by its domain and snake case alias (REQ-325, REQ-641): the
    // physical schema qualifies only its stored name, and a qualified name never falls back to the
    // bare one (REQ-1366). registerOfferedTable registers it in domain pet-store.
    await registerOfferedTable(page, sourceId, "grpc_remote", "ListBreeds", [
      "name",
      "species",
      "avg_lifespan_years",
    ]);

    // 3. SQL page — the demo server's 3 deterministic breed rows
    const rows = await runSqlOnPage(
      page,
      `SELECT name, species FROM pet_store.${namespace}__animal_catalog__list_breeds ORDER BY name`,
    );
    expect(rows).toHaveLength(3);
    expect(rows.map((r) => r[0])).toEqual(["Holland Lop", "Labrador Retriever", "Siamese"]);
  });
});

for (const c of [
  { type: "soda", checker: "Soda", checkType: "row_count" },
  {
    type: "great_expectations",
    checker: "Great Expectations",
    checkType: "expect_table_row_count_to_be_between",
  },
] as const) {
  test.describe(`${c.type}: source to query through the UI (REQ-1742)`, () => {
    test(`add the source, attach a rule to an existing table, dry-run it`, async ({ page }) => {
      // REQ-1742: the register+dry-run shape below (create the checker source, pick an already-
      // governed table via the DQ contract panel — RegisterTableForm.tsx's `isChecker` branch —
      // add a dataset-scope rule, dry-run it) is this SourceType's genuine "create a datasource,
      // register a table, run my data" analog; a plain SELECT does not reflect what soda/
      // great_expectations actually do (they scan an existing table via a contract, they are not
      // a queryable relation of their own — provisa/dq/contract.py). A narrower slice of this same
      // flow (using the shipped dq-checker/dq-soda baked sources, no dry run) already has its own
      // green coverage in tables-register-dq.spec.ts. What this test adds — creating the checker
      // SOURCE itself via the Sources form, then dry-running a NEW contract on it.
      // 2026-09-15: was unconditionally skipped here pending re-verification of the browser-driven
      // flow after the google_sheets test crashed the shared backend in the same run (see that
      // test's own history — root-caused and fixed). Un-skipped.
      test.setTimeout(120000);
      const stamp = Date.now();
      const sourceId = `e2e_${c.type}_${stamp}`;
      const resultsTable = `e2e_${c.type}_vets_scan_${stamp}`;

      // 1. Sources form — a checker source's connection is the pgwire endpoint its scans dial
      // back through, entered like any database's (#276).
      await openSourcesForm(page);
      await page.getByTestId("sources-id-input").fill(sourceId);
      await page.getByTestId("sources-type-select").selectOption(c.type);
      await fillCheckerConnection(page);
      await submitSourceAndExpectListed(page, sourceId, { setupFlow: false });

      // 2. Register Table form — a checker source has no schema/table picker, only the DQ
      // contract panel; it IS the table picker (RegisterTableForm.tsx REQ-1663). Point it at an
      // already-registered, already-populated table (pet-store-sqlite's `vets`, config/
      // provisa-install.yaml) rather than SELECTing rows, which is what this SourceType actually
      // does end to end.
      await openRegisterForm(page, sourceId);
      await expect(page.getByTestId("register-table-dq")).toBeVisible();
      await expect(page.getByTestId("register-table-schema-select")).toHaveCount(0);

      await page.getByTestId("dq-dataset-table-select").click();
      await page.getByRole("option", { name: "pet_store.vets", exact: true }).click();
      await expect(page.getByTestId("register-table-dq-results-table")).toHaveValue("vets_quality");
      await page.getByTestId("register-table-dq-results-table").fill(resultsTable);

      // The alias field defaults to `${table}_quality` (RegisterTableForm.tsx) — "vets_quality"
      // for pet_store.vets regardless of which checker source is scanning it, which collides
      // with the shipped dq-soda demo source's own "vets_quality" alias on the same table
      // (dq-soda.quality). Give this run's alias the same uniqueness stamp resultsTable already
      // carries so it never collides with the baked demo data or another run of this test.
      await page.getByTestId("register-table-alias").fill(`vets_quality_${stamp}`);

      // A dataset-scope row_count / row-count-between rule needs no column pick.
      await page.getByTestId("dq-check-type").click();
      await page.getByRole("option", { name: c.checkType, exact: true }).click();
      if (await page.getByTestId("dq-comparator").isVisible()) {
        await page.getByTestId("dq-comparator").click();
        await page.getByRole("option", { name: "must_be_greater_than", exact: true }).click();
        await page.getByTestId("dq-threshold").fill("0");
      }
      if (await page.getByTestId("dq-param-min_value").isVisible()) {
        await page.getByTestId("dq-param-min_value").fill("0");
        await page.getByTestId("dq-param-max_value").fill("1000000");
      }
      await page.getByTestId("dq-add-check").click();
      await expect(page.getByTestId("dq-check-rows")).toContainText(c.checkType);

      // dqVisibleTo (which roles may see the results table) defaults to every role the moment a
      // checker source is picked (RegisterTableForm.tsx line 142) — nothing to fill in here.

      // Run the dry run for real BEFORE submitting — this is the checker's "query my data"
      // analog, and it works standalone (dryRunContract scans through sourceId + contractText
      // directly, independent of whether the results table has been registered yet).
      const dryRunResponse = withBody(
        page.waitForResponse(
          (r) =>
            r.url().includes("/admin/graphql") &&
            (r.request().postData() ?? "").includes("DryRunDqContract"),
          { timeout: 30000 },
        ),
      );
      await page.getByTestId("dq-dry-run").click();
      // The server's own answer, asserted whole: the panel renders only its message and checks,
      // so a GraphQL error or a refusal shows here with its text rather than as an empty alert.
      const dryRunBody = (await dryRunResponse).json<{
        errors?: unknown;
        data: { dryRunDqContract: { success: boolean } };
      }>();
      expect(dryRunBody.errors, JSON.stringify(dryRunBody)).toBeUndefined();
      expect(dryRunBody.data.dryRunDqContract.success, JSON.stringify(dryRunBody)).toBe(true);
      await expect(page.getByTestId("dq-dry-run-result")).toBeVisible({ timeout: 30000 });
      const outcomeBadge = page.getByTestId("dq-dry-run-result").locator(".mantine-Badge-root");
      // A dry run that could not scan says why in the result; the failure names it.
      const said = await page.getByTestId("dq-dry-run-result").innerText();
      await expect(outcomeBadge.first(), `the dry run answered: ${said}`).toBeVisible();
      await expect(outcomeBadge.first()).toHaveText(/pass|fail/);

      // Complete the registration too — the results table lands in the tables list carrying the
      // checker it runs under, same assertion tables-register-dq.spec.ts makes for the shipped
      // dq-checker/dq-soda baked sources; here it's a source this test created itself.
      await page.getByTestId("register-table-dq-scan-interval").fill("3600");
      await page.getByTestId("register-table-submit").click();
      // REQ-2109: the chosen table's settings follow in the editor's sections; Save registers it.
      await saveRegistration(page);
      // Registered under its result relation's name, <name>_<source>_dq (REQ-1443).
      const relation = `${resultsTable}_${sourceId.replaceAll("-", "_")}_dq`;
      // The list shows 50 rows a page and every spec before this one has added tables, so the new
      // one can be on any page: filter the list to it.
      await page
        .getByRole("searchbox", { name: /Filter by source, domain, or table/ })
        .fill(relation);
      const badge = page.getByTestId(`tables-checker-${relation}`);
      await expect(badge).toBeVisible({ timeout: 20000 });
      await expect(badge).toHaveText(c.checker);
    });
  });
}
