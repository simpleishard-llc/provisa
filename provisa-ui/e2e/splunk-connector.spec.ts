// Copyright (c) 2026 Kenneth Stott
// Canary: e81bdcec-3a6a-4695-a85c-a9a6a0159d4b
// Canary: placeholder
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.

import https from "https";
import { exec, spawnSync } from "child_process";
import os from "os";
import { test, expect, TRINO_BACKEND_URL, routeUiToTrinoBackend } from "./coverage";
import { E2E_HOST_PORTS } from "./demo-source-containers";
import { retireSourceTables, testSourceId } from "./retire-source-tables";
import { isAssignableDomain } from "../src/lib/internalDomains";
import { addSourceOfType, listedTableNames } from "./source-to-query-helpers";

// This attempt's own source, its stamp and schema, set in beforeEach (REQ-2248: the source is
// kept after the test, with its table retired, and a retired table keeps its name and key, so a
// retry or a later run registers under names no earlier attempt holds).
let SOURCE_ID = "";
let STAMP = "";
// REQ-1730: the splunk catalog's schema is the sql-normalized source id on every engine
// (trino_connectors.TrinoSplunkConnector passes it as the catalog's `schema`, as
// the DuckDB pgwire bridge exposes it), not the fixed literal "splunk".
let SCHEMA = "";
// Trino backend: register_source() creates a real Trino catalog so the schema dropdown populates.
// DuckDB backend's register_source() is a no-op — the schema dropdown would stay empty.
const ADMIN_GQL = `${TRINO_BACKEND_URL}/admin/graphql`;

// Splunk management port — mapped to host from Docker container.
// Must match the -p flag in beforeAll's docker run command.
const SPLUNK_MGMT_PORT = Number(
  process.env.SPLUNK_MGMT_PORT ?? E2E_HOST_PORTS.splunkConnector.management,
);
const SPLUNK_URL = `https://localhost:${SPLUNK_MGMT_PORT}`;

// Splunk source config seen by Trino:
// The container is joined to provisa_default with alias "splunk" so Trino
// resolves it at splunk:8089 on the project network (container port unchanged).
const SPLUNK_HOST = "splunk";
const CONTAINER_SPLUNK_PORT = 8089;

// Must match SPLUNK_PASSWORD set in the docker run command below.
const SPLUNK_ADMIN_PASSWORD = "Provisa_2026!";

const CONTAINER_NAME = "e2e-splunk-connector";

// The core compose project's default network — Trino runs here and must reach
// the splunk container by its alias for federation queries to work.
const DOCKER_NETWORK = process.env.PROVISA_E2E_DOCKER_NETWORK ?? "provisa_default";

// visibleTo must be non-empty — empty list means "visible to no role" in Provisa's governance model
const INTERNAL_SERVER_COLUMNS = [
  { name: "time", visibleTo: ["developer", "org_admin", "analyst"] },
  { name: "host", visibleTo: ["developer", "org_admin", "analyst"] },
  { name: "source", visibleTo: ["developer", "org_admin", "analyst"] },
  { name: "sourcetype", visibleTo: ["developer", "org_admin", "analyst"] },
];

async function gql(query: string, variables: Record<string, unknown> = {}) {
  // 120s: backend may be processing a Trino catalog init; fail explicitly rather than hanging
  // indefinitely and consuming the entire test timeout with no diagnostic error.
  const res = await fetch(ADMIN_GQL, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ query, variables }),
    signal: AbortSignal.timeout(120000),
  });
  return res.json();
}

async function getSplunkSessionKey(): Promise<string> {
  return new Promise((resolve, reject) => {
    const body = `username=admin&password=${encodeURIComponent(SPLUNK_ADMIN_PASSWORD)}&output_mode=json`;
    const req = https.request(
      `${SPLUNK_URL}/services/auth/login`,
      {
        method: "POST",
        rejectUnauthorized: false,
        headers: {
          "Content-Type": "application/x-www-form-urlencoded",
          "Content-Length": Buffer.byteLength(body),
        },
      },
      (res) => {
        let data = "";
        res.on("data", (chunk) => (data += chunk));
        res.on("end", () => {
          try {
            const parsed = JSON.parse(data) as { sessionKey?: string };
            if (!parsed.sessionKey) reject(new Error(`Splunk login failed: ${data}`));
            else resolve(parsed.sessionKey);
          } catch (e) {
            reject(e);
          }
        });
      },
    );
    req.on("error", reject);
    // Per-request timeout: if Splunk TCP connects but hangs on HTTP, fail after 5s
    // rather than blocking until the test's own timeout.
    req.setTimeout(5000, () => req.destroy(new Error("getSplunkSessionKey: request timeout")));
    req.write(body);
    req.end();
  });
}

/** Wait until the container's own readiness check passes, as the compose fixtures do
 * (docker-compose.test.yml's splunk healthcheck).
 *
 * A login is not readiness: Splunk accepts one while the image is still provisioning it, and the
 * provisioning takes the runner's CPU from everything beside it. Run 50926852644: begun at the
 * first login, /sources had no header 27 s after the navigation, its module graph and its sources
 * query each several times slower than usual. */
async function waitForSplunk(timeoutMs = 420_000): Promise<void> {
  const deadline = Date.now() + timeoutMs;
  let last = "";
  while (Date.now() < deadline) {
    const check = spawnSync("docker", ["exec", CONTAINER_NAME, "/sbin/checkstate.sh"], {
      encoding: "utf8",
    });
    if (check.status === 0) return;
    last = `exit ${check.status}: ${check.stdout}${check.stderr}`.trim();
    await new Promise((r) => setTimeout(r, 5_000));
  }
  throw new Error(`Splunk container did not become ready within ${timeoutMs}ms (${last})`);
}

// WIP measurement, removed before landing.
const T0 = Date.now();
const say = (m: string) => console.log(`[probe +${((Date.now() - T0) / 1000).toFixed(1)}s] ${m}`);
let sampler: ReturnType<typeof setInterval> | undefined;
function startSampler() {
  sampler = setInterval(() => {
    exec(
      `docker exec ${CONTAINER_NAME} /sbin/checkstate.sh >/dev/null 2>&1; echo "ready=$?"; docker stats --no-stream --format '{{.Name}} {{.CPUPerc}} {{.MemUsage}}' | tr '\\n' ';'; free -m | sed -n 2,3p | tr '\\n' ';'; ps -eo pcpu,comm --sort=-pcpu | head -6 | tr '\\n' ';'`,
      (_e, out) =>
        say(
          `load=${os.loadavg()[0].toFixed(1)} cpus=${os.cpus().length} ${out.replace(/\n/g, " ")}`,
        ),
    );
  }, 5000);
}
async function waitForLogin(): Promise<void> {
  const deadline = Date.now() + 420_000;
  while (Date.now() < deadline) {
    try {
      await getSplunkSessionKey();
      return;
    } catch {
      await new Promise((r) => setTimeout(r, 10_000));
    }
  }
  throw new Error("no login");
}

async function getDomainId(): Promise<string> {
  const res = await gql(`{ domains { id } }`);
  const domains: Array<{ id: string }> = res.data?.domains ?? [];
  // The first domain a table may be put into: the form offers no internal one (meta, ontology, ops).
  const d = domains.find((d) => isAssignableDomain(d.id));
  if (!d) {
    throw new Error(
      `no assignable domain among ${JSON.stringify(domains)}: ${JSON.stringify(res)}`,
    );
  }
  return d.id;
}

for (const [n, gate] of ["warmup", "login", "ready", "login", "ready"].entries()) {
  test.describe(`${n} ${gate}`, () => {
    test.describe.configure({ retries: 0 });
    test.beforeAll(async () => {
      // Splunk's cold start (image pull + first boot) dominates this spec: up to 420 s before the
      // container is ready. Doing it here rather than in the test body keeps it off the
      // test clock, so a slow boot no longer expires the test wall on whichever assertion the timer
      // happened to reach — it fails the hook with waitForSplunk's own explicit message instead.
      test.setTimeout(600_000);
      // Remove any stale container from a prior run, then start fresh.
      spawnSync("docker", ["rm", "-f", CONTAINER_NAME], { stdio: "pipe" });
      const result = spawnSync(
        "docker",
        [
          "run",
          "-d",
          "--name",
          CONTAINER_NAME,
          // Publish management port to host so this test process can authenticate.
          "-p",
          `${SPLUNK_MGMT_PORT}:8089`,
          // Join the core project's network with alias "splunk" so Trino can reach
          // splunk:8089 for federation queries (the source's host field).
          "--network",
          DOCKER_NETWORK,
          "--network-alias",
          SPLUNK_HOST,
          "-e",
          "SPLUNK_START_ARGS=--accept-license",
          "-e",
          "SPLUNK_GENERAL_TERMS=--accept-sgt-current-at-splunk-com",
          "-e",
          `SPLUNK_PASSWORD=${SPLUNK_ADMIN_PASSWORD}`,
          "splunk/splunk:latest",
        ],
        { stdio: "pipe" },
      );
      if (result.status !== 0) {
        throw new Error(`Failed to start Splunk container: ${result.stderr.toString()}`);
      }
      say(`gate=${gate}: container started`);
      startSampler();
      if (gate === "login") await waitForLogin();
      else await waitForSplunk();
      say(`gate=${gate}: gate passed`);

      // Trino begins connecting to Splunk immediately after the container is up, causing transient
      // backend errors. Wait for the Trino backend to stabilise before any test navigates — poll
      // /health until stable or 60 s elapsed.
      const deadline = Date.now() + 60_000;
      while (Date.now() < deadline) {
        try {
          const r = await fetch(`${TRINO_BACKEND_URL}/health`);
          if (r.ok) break;
        } catch {
          // backend not yet reachable
        }
        await new Promise((res) => setTimeout(res, 3000));
      }
    });

    test.afterAll(() => {
      clearInterval(sampler);
      spawnSync("docker", ["rm", "-f", CONTAINER_NAME], { stdio: "pipe" });
    });

    test.beforeEach(() => {
      SOURCE_ID = testSourceId("splunk");
      STAMP = SOURCE_ID.split("_").pop()!;
      SCHEMA = SOURCE_ID.replace(/-/g, "_");
    });

    // The test retires the table it registered and leaves its source (REQ-2248).
    test.afterEach(async () => {
      await retireSourceTables(gql, SOURCE_ID);
    });

    test("splunk connector: add source and query internal_server", async ({ page }) => {
      // beforeAll has already paid for the Splunk cold start and the backend stabilisation; what is
      // left on this clock is the UI walk plus the Trino catalog init behind the schema dropdown.
      test.setTimeout(420_000);

      // ── 0. Splunk is up (beforeAll waited); take a session key for the seed step ──
      const sessionKey = await getSplunkSessionKey();

      // Redirect the UI's API calls from the default DuckDB backend to the Trino backend so
      // that register_source() creates a real Trino catalog and schema enumeration succeeds.
      // The Apollo client uses relative URLs (/admin/graphql) so the browser sends requests
      // to the UI origin (http://localhost:3901); Vite proxies them server-side. Intercepting
      // at the UI origin redirects them to the Trino backend before Vite's proxy fires.
      // `**`, not `*`: Playwright compiles a single star to `([^/]*)`, which stops at the first slash,
      // so `/admin*` matched nothing the app actually calls — every request, /admin/graphql included,
      // fell through to Vite and reached the default DuckDB backend instead. The source was then
      // registered against a backend whose register_source() is a no-op for this connector, so the
      // schema dropdown this test waits on could never populate. `**` compiles to `(.*)` and matches
      // the full path.
      await routeUiToTrinoBackend(page);

      // ── 1. Add Splunk source via UI ───────────────────────────────────────────
      say(`gate=${gate}: goto /sources`);
      await page.goto("/sources");
      say(`gate=${gate}: loaded`);
      await page.waitForSelector(".page-header", { timeout: 15000 });
      say(`gate=${gate}: header`);

      await addSourceOfType(page, "splunk");

      // Native inputs are inside <label> elements in the source form
      await page.locator('[data-testid="sources-id-input"]').fill(SOURCE_ID);
      await page.locator('[data-testid="sources-type-select"]').selectOption("splunk");

      // Mantine TextInput/NumberInput/PasswordInput/Checkbox: data-testid is forwarded to the
      // underlying <input> element directly — selectors target data-testid with no child combinator.
      await page.waitForSelector('[data-testid="splunk-host-input"]', { timeout: 10000 });
      await page.locator('[data-testid="splunk-host-input"]').fill(SPLUNK_HOST);
      await page.locator('[data-testid="splunk-port-input"]').fill(String(CONTAINER_SPLUNK_PORT));
      await page.locator('[data-testid="splunk-auth-token-input"]').fill(sessionKey);

      // Check "Disable SSL Validation" — Splunk uses self-signed cert in Docker
      await page.locator('[data-testid="splunk-disable-ssl-checkbox"]').check();

      await page.locator('[data-testid="sources-submit"]').click();

      // Wait for source row to appear in list
      await expect(page.locator(".data-table td").filter({ hasText: SOURCE_ID })).toBeVisible({
        timeout: 30000,
      });

      // ── 2. Open table form and verify Splunk schema and tables are enumerated ─
      await page.goto("/tables");
      await page.waitForSelector(".page-header", { timeout: 15000 });

      await page.getByTestId("tables-add-toggle").click();
      await page.waitForSelector(".form-card", { timeout: 5000 });

      // Wait for source to appear in dropdown — Apollo cache-and-network may serve stale
      // data initially; the network fetch updates the cache within a few seconds.
      await page.waitForFunction(
        (id: string) => {
          const sel = document.querySelector<HTMLSelectElement>(
            '[data-testid="register-table-source-select"]',
          );
          return Array.from(sel?.options ?? []).some((o) => o.value === id);
        },
        SOURCE_ID,
        { timeout: 15000 },
      );
      await page.locator('[data-testid="register-table-source-select"]').selectOption(SOURCE_ID);

      // Wait for Domain dropdown to have options
      await page.waitForFunction(
        () => {
          const sel = document.querySelector<HTMLSelectElement>(
            '[data-testid="register-table-domain-select"]',
          );
          return sel != null && sel.options.length > 1;
        },
        { timeout: 10000 },
      );
      const domainSelect = page.locator('[data-testid="register-table-domain-select"]');
      const firstDomain = await domainSelect.locator("option").nth(1).getAttribute("value");
      await domainSelect.selectOption(firstDomain!);

      // Wait for the source's schema to appear — Trino Splunk catalog loads asynchronously after the source
      // is registered; allow 180s for Trino catalog initialisation + schema query. Splunk's cold start
      // is already paid for in beforeAll, so this budget covers only the catalog handshake.
      await page.waitForFunction(
        (schema) => {
          const sel = document.querySelector<HTMLSelectElement>(
            '[data-testid="register-table-schema-select"]',
          );
          return Array.from(sel?.options ?? []).some((o) => o.value === schema);
        },
        SCHEMA,
        { timeout: 180000 },
      );

      await page.locator('[data-testid="register-table-schema-select"]').selectOption(SCHEMA);

      // Wait for internal_server table to appear: the Tables field (REQ-2234) lists them in its open list.
      const tablesField = page.getByTestId("register-tables-field").getByRole("combobox");
      await expect(tablesField).toBeEnabled({ timeout: 30000 });
      await tablesField.click();
      await expect(page.getByRole("option", { name: /^internal_server/ })).toBeVisible({
        timeout: 30000,
      });
      const tableOptions = await listedTableNames(page);
      await page.keyboard.press("Escape");

      expect(tableOptions).toContain("internal_server");
      expect(tableOptions).toContain("internal_audit_logs");

      // ── 3. Register 'internal_server' via GQL ────────────────────────────────
      const domainId = await getDomainId();
      const registerResult = await gql(
        `mutation R($input: TableInput!) { registerTable(input: $input) { success message } }`,
        {
          input: {
            sourceId: SOURCE_ID,
            domainId,
            schemaName: SCHEMA,
            tableName: "internal_server",
            // This attempt's own model name: an earlier attempt's retired internal_server keeps its
            // name in the domain (REQ-2248).
            alias: `e2e_${STAMP}_internal_server`,
            columns: INTERNAL_SERVER_COLUMNS,
          },
        },
      );

      expect(
        registerResult.errors,
        `registerTable errors: ${JSON.stringify(registerResult.errors)}`,
      ).toBeUndefined();
      expect(registerResult.data?.registerTable?.success).toBe(true);

      await page.goto("/tables");
      await page.waitForSelector(".page-header", { timeout: 15000 });
      await expect(page.locator(".data-table td").filter({ hasText: SOURCE_ID })).toBeVisible({
        timeout: 15000,
      });

      // ── 4. Query internal_server via GQL data endpoint ───────────────────────
      // 60s: schema introspect should be fast; if backend hangs, fail with a clear error.
      const introRes = await fetch(`${TRINO_BACKEND_URL}/data/graphql`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ query: `{ __schema { queryType { fields { name } } } }` }),
        signal: AbortSignal.timeout(60000),
      });
      const introData = await introRes.json();
      const allFields: string[] =
        introData.data?.__schema?.queryType?.fields?.map((f: { name: string }) => f.name) ?? [];
      const tableField = allFields.find(
        (f) =>
          f.toLowerCase().includes(STAMP) &&
          f.toLowerCase().endsWith("internalserver") &&
          !f.toLowerCase().includes("aggregate"),
      );
      expect(
        tableField,
        `internal_server field not found. Available: ${allFields.join(", ")}`,
      ).toBeDefined();

      // 180s: Trino→Splunk JDBC query; Splunk data is indexed so allow extra time for the
      // connector to execute the search and stream results back through Trino.
      const dataRes = await fetch(`${TRINO_BACKEND_URL}/data/graphql`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ query: `{ ${tableField} { host source } }` }),
        signal: AbortSignal.timeout(180000),
      });
      const queryResult = await dataRes.json();
      expect(
        queryResult.errors,
        `query errors: ${JSON.stringify(queryResult.errors)}`,
      ).toBeUndefined();
      const rows: Array<{ host: string; source: string }> = queryResult.data?.[tableField!] ?? [];
      // Large datasets are redirected to MinIO; row_count confirms data exists.
      const rowCount = rows.length > 0 ? rows.length : (queryResult.redirect?.row_count ?? 0);
      expect(rowCount).toBeGreaterThan(0);
    });
  });
}
