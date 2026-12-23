// Copyright (c) 2026 Kenneth Stott
// Canary: 28ec90e3-f56d-47df-81ca-eed6b47465a2
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { defineConfig } from "@playwright/test";
import { execFileSync } from "child_process";
import * as fs from "fs";
import * as path from "path";
import { fileURLToPath } from "url";
import { LIVE_MODEL_YAML } from "./e2e/liveModel";
import { E2E_PUBLIC_URL } from "./e2e/publicUrl";

// Load root .env so live-backend tests receive AWS credentials
const __dirname = path.dirname(fileURLToPath(import.meta.url));
const rootEnv = path.resolve(__dirname, "../.env");
if (fs.existsSync(rootEnv)) {
  for (const line of fs.readFileSync(rootEnv, "utf8").split("\n")) {
    const trimmed = line.trim();
    if (!trimmed || trimmed.startsWith("#") || !trimmed.includes("=")) continue;
    const [k, ...rest] = trimmed.split("=");
    const key = k.trim();
    let value = rest.join("=").trim();
    if (
      value.length >= 2 &&
      ((value.startsWith('"') && value.endsWith('"')) ||
        (value.startsWith("'") && value.endsWith("'")))
    ) {
      value = value.slice(1, -1);
    }
    if (!process.env[key]) process.env[key] = value;
  }
}

// The test instance's store credentials (tests/store_credentials.py, their one home): every compose
// command a spec or this config runs reads docker-compose.core.yml, which sets none of its own, and
// the backends sign in to its stores with them. A value the run was given wins.
for (const line of execFileSync(
  "bash",
  [path.resolve(__dirname, "../scripts/ci/test-store-env.sh")],
  {
    encoding: "utf8",
  },
).split("\n")) {
  const at = line.indexOf("=");
  if (at > 0 && !process.env[line.slice(0, at)])
    process.env[line.slice(0, at)] = line.slice(at + 1);
}

// Firebird's DuckDB community extension needs the native libfbclient at ATTACH time (no bundled
// copy), and Playwright can only hand a webServer env that's already set before it boots — a spec
// registering firebird mid-run can't inject it after the fact. scripts/resolve_firebird_client_lib.py
// resolves the same cached path tests/integration/test_firebird_source_e2e.py self-provisions
// (~/.cache/provisa-fdw/firebird-client-<version>-<arch>/), so running it here means a bare
// `npx playwright test` Just Works for source-to-query-community-ext.spec.ts and engine-swap.spec.ts's
// firebird case, instead of requiring every invoker to remember an undocumented manual export
// (reproduced live 2026-09-16: engine-swap's firebird case failed for exactly this reason).
// Best-effort — a run that touches no firebird spec pays nothing if this fails (offline, no
// cached copy, unsupported platform); DuckDB's own ATTACH-time error is clear enough on its own.
if (!process.env.DUCKDB_FIREBIRD_CLIENT_LIBRARY) {
  try {
    process.env.DUCKDB_FIREBIRD_CLIENT_LIBRARY = execFileSync(
      path.resolve(__dirname, "../.venv/bin/python"),
      [path.resolve(__dirname, "../scripts/resolve_firebird_client_lib.py")],
      { encoding: "utf8" },
    ).trim();
  } catch {
    // handled above
  }
}

// REQ-1363: the e2e harness must never share ports, ports, or on-disk state with the
// interactive dev environment (start-ui.sh). Every service the backend binds is
// isolated: HTTP, UI, gRPC, Arrow Flight, bolt, MCP, pgwire, and the DuckDB
// materialize store (a single-writer file — two backends attaching it concurrently
// deadlock/error). All defaults are distinct from start-ui.sh's and from each other.
const E2E_UI_PORT = Number(process.env.PROVISA_E2E_UI_PORT ?? 3901);
const E2E_API_PORT = Number(process.env.PROVISA_E2E_API_PORT ?? 8901);
// One backend PER PLAYWRIGHT WORKER, not one shared by all of them. `state.schema_version`
// (api/app.py) is a process-global counter bumped by every schema rebuild, and the UI's Apollo
// link (src/apolloClient.ts) calls client.resetStore() the moment it sees X-Schema-Version
// change — which empties every active query's data. With one backend behind six workers, any
// worker's table mutation blanked the table lists the other five were mid-assertion on:
// tables-register, tables-enable-aggregates, metrics-detail-edit, mv-cascade-propagation and
// the mv/graph specs all failed in parallel and all passed at --workers=1. Per-worker orgs
// cannot fix it — state.tables and state.schema_version are single-org process state
// (native_backend.py's REQ-1266 guard) — so the isolation boundary has to be the process.
// Each backend gets its own contiguous 10-port block, data dir, config copy, control-plane
// files and org. Block 0 keeps today's 8901-8906 so a single-worker run is unchanged; the
// demo servers on 8907/8908 sit in the gap above it.
const E2E_WORKERS = Number(process.env.PROVISA_E2E_WORKERS ?? 4);
if (!Number.isInteger(E2E_WORKERS) || E2E_WORKERS < 1) {
  throw new Error(`PROVISA_E2E_WORKERS must be a positive integer, got: ${E2E_WORKERS}`);
}
// Block layout, offset from the block's own base: 0 http, 1 grpc, 2 flight, 3 bolt, 4 mcp,
// 5 pgwire — so block 0 reproduces the previous flat 8901/8902/8903/8904/8905/8906 exactly.
const backendPort = (worker: number) => E2E_API_PORT + worker * 10;
// Each backend's own ports for the pgwire servers it starts (a files, SharePoint or Splunk source's,
// REQ-955), named to it as PROVISA_PGWIRE_PORTS: two per server, the endpoint and its Calcite
// child. Left to scan from 5433, two backends starting a server at the same moment both found 5433
// free and one of them lost it -- "pgwire server port 5433 still bound 30s after the launcher
// exited" -- a spec that passes alone failing beside another worker's (file-connector beside
// file-connector-multi-format). A block per worker, as the pytest harness leases its own.
// Above provisa/core/port_lease.py's range (21100-25599), from which a pytest session on the same machine
// leases its ports: a block inside it could be handed to a test stack mid-run. In the span
// e2e/demo-source-containers.ts E2E_HOST_PORTS keeps for the test stacks, past its last port.
const PGWIRE_PORTS_BASE = Number(process.env.PROVISA_E2E_PGWIRE_PORTS_BASE ?? 31400);
const PGWIRE_PORTS_PER_WORKER = 40;
const pgwirePorts = (worker: number) =>
  Array.from(
    { length: PGWIRE_PORTS_PER_WORKER },
    (_, i) => PGWIRE_PORTS_BASE + worker * PGWIRE_PORTS_PER_WORKER + i,
  ).join(",");
// REQ-2226: each backend's own block for the Flight listeners its local code calls read their tables
// over (a listener per call), above every worker's pgwire block.
const MINTED_FLIGHT_BASE = Number(process.env.PROVISA_E2E_MINTED_FLIGHT_BASE ?? 27600);
const MINTED_FLIGHT_PER_WORKER = 8;
const mintedFlightPort = (worker: number) => MINTED_FLIGHT_BASE + worker * MINTED_FLIGHT_PER_WORKER;
// Trino-backed E2E backend — a second isolated backend instance for sharepoint/splunk
// tests that require Trino catalog creation (TrinoBackend.register_source creates the
// catalog; NativeBackend.register_source is a no-op so the schema dropdown never
// populates). Uses a minimal config (domains only, no pre-registered sources) to
// avoid the TrinoPgBackedConnector PG-host networking complexity at startup.
//
// Based at 8990, well above the per-worker blocks: at the old 8910 it sat inside worker 1's
// block (8911-8916) and the two backends fought for the same ports.
const E2E_TRINO_API_PORT = Number(process.env.PROVISA_E2E_TRINO_API_PORT ?? 8990);
const E2E_TRINO_GRPC_PORT = Number(process.env.PROVISA_E2E_TRINO_GRPC_PORT ?? 8991);
const E2E_TRINO_FLIGHT_PORT = Number(process.env.PROVISA_E2E_TRINO_FLIGHT_PORT ?? 8992);
const E2E_TRINO_BOLT_PORT = Number(process.env.PROVISA_E2E_TRINO_BOLT_PORT ?? 8993);
const E2E_TRINO_MCP_PORT = Number(process.env.PROVISA_E2E_TRINO_MCP_PORT ?? 8994);
const E2E_TRINO_PGWIRE_PORT = Number(process.env.PROVISA_E2E_TRINO_PGWIRE_PORT ?? 8995);
// provisa-install.yaml (the config this harness boots from) statically registers a
// graphql-demo and a petstore-mock source. Both default to compose-network hostnames
// (graphql-demo:4000, petstore-mock:8080) that don't resolve outside docker-compose, so
// any cross-source query touching them fails with a connection error unless this harness
// runs the same host-process demo servers run-demo-servers.sh uses and points the API
// server's env at them.
const E2E_GRAPHQL_DEMO_PORT = Number(process.env.PROVISA_E2E_GRAPHQL_DEMO_PORT ?? 8907);
const E2E_PETSTORE_PORT = Number(process.env.PROVISA_E2E_PETSTORE_PORT ?? 8908);
// A stand-in for the public countries GraphQL API (tests/fixtures/countries_api): the Hasura
// sample's remote schema, which hasura-import.spec.ts points the import at, so no spec reads an
// outside service. 8909 is the last free port in the gap above block 0 (8901-8906, 8910).
const E2E_COUNTRIES_PORT = Number(process.env.PROVISA_E2E_COUNTRIES_PORT ?? 8909);
const E2E_DATA_DIR =
  process.env.PROVISA_E2E_DATA_DIR ?? path.resolve(__dirname, "../.playwright-data");
// This config module is evaluated in EVERY process Playwright starts: the runner once, and then each
// worker (and each replacement worker a retry spawns). Only the runner starts the webServers, so only
// the runner may touch on-disk run state — a worker re-running the seed steps below would delete the
// control-plane files and overwrite the config out from under the already-running backend. That is
// exactly what produced mid-run "no such table: roles / node_ids / rel_ids": the SQLite files were
// unlinked while the backend held them, and its next connection opened a fresh empty database.
// Workers get TEST_WORKER_INDEX in their env; the runner process never has it.
const IS_RUNNER = process.env.TEST_WORKER_INDEX === undefined;
// Lane selection. `core` is every spec that runs on the DuckDB (NativeBackend) backend — 37 of the
// 39 specs — and needs no container at all: the control plane runs on SQLite (see
// E2E_CONTROL_PLANE below) and the cache is embedded fakeredis (neither config sets
// cache.redis_url and no REDIS_URL is exported, so app.py resolves state.redis_url to None).
// `trino` is the two connector specs (sharepoint, splunk) that require TrinoBackend.register_source
// to create a catalog. `all` runs both and is the default so a bare `npx playwright test` on a dev
// box behaves exactly as before.
// The specs that address the Trino backend (TRINO_BACKEND_URL from e2e/coverage.ts). Kept as one
// literal so the project split and the lane's server list cannot drift apart.
//
// REQ-1763 amendment (2026-09-15): added source-to-query-olap-lake-trino.spec.ts. Its four cases
// (pinot/hive_s3/hive/druid) used to live inside source-to-query-olap-lake.spec.ts, which stayed
// in the default "core" project's testMatch (not listed here) on the theory that a routine run
// used PROVISA_E2E_LANE=all and so started the Trino backend anyway. That theory was wrong for
// real CI: .github/workflows/ui-e2e-core.yml hardcodes PROVISA_E2E_LANE=core, so RUNS_TRINO below
// is false there and the Trino-backed webServer never starts — every one of those four cases
// routed (via routeToTrinoBackend) to a backend that was never running, structurally unreachable
// under the exact env the real core-lane workflow sets. Verified live in this session: with
// PROVISA_E2E_LANE=core, the webServer list this config produces has no entry for
// E2E_TRINO_API_PORT (8990) at all, and `--project=core -g pinot` still selects the test. Splitting
// those four cases into their own file and listing it here (so "core"'s testIgnore excludes it and
// "trino"'s testMatch includes it) is the actual fix — the previous placement's "must be run with
// LANE=all/=trino" comment described an invocation nothing in CI ever performs.
const TRINO_SPECS = [
  "**/sharepoint-connector.spec.ts",
  "**/splunk-connector.spec.ts",
  "**/source-to-query-olap-lake-trino.spec.ts",
];
// The cross-engine swap harness (REQ-1730): registers against the DuckDB backend, then requeries
// against the Trino one — it needs BOTH webServer entries up and sharing one Postgres control-plane
// org schema (PROVISA_E2E_ORG_ID == PROVISA_E2E_TRINO_ORG_ID), which no ordinary core/trino run
// sets up. Excluded from "core" the same way TRINO_SPECS is: a routine core-lane run has no Trino
// backend at all and this spec would just fail on a missing PROVISA_E2E_TRINO_CONFIG.
const SWAP_SPECS = [
  "**/engine-swap.spec.ts",
  "**/engine-swap-reboot.spec.ts",
  "**/engine-swap-reboot-engines.spec.ts",
];
// The specs that register or query a live cloud warehouse (Snowflake, Databricks, BigQuery, Fabric)
// and Google Sheets, each billed or metered by its vendor. Maintainer 2026-10-29: the core UI lane
// never touches a live warehouse; these are the "warehouse" project, which only the nightly
// warehouse lane runs (integration-suite-lanes.yml warehouse-ui) and which "core" excludes the way
// it excludes TRINO_SPECS. (The engine-swap specs that seed a warehouse are SWAP_SPECS, already
// outside "core".)
const WAREHOUSE_SPECS = ["**/source-to-query-cloud-warehouse.spec.ts"];
// The same, for a case that shares its file with others: matched by title (google_sheets, in
// source-to-query-special-cases.spec.ts, whose other cases stay in "core").
const WAREHOUSE_TITLE_SPECS = ["**/source-to-query-special-cases.spec.ts"];
const WAREHOUSE_TITLES = /\bgoogle_sheets: source to query through the UI\b/;
// Specs whose sources only an amd64 host can boot (exasol/docker-db never turns healthy under an
// arm64 host's emulation). The core project collects them only on an amd64 host — ui-e2e-core.yml's
// ubuntu-latest runner — so an arm64 dev box never collects them rather than skipping them.
const AMD64_ONLY_SPECS = ["**/source-to-query-exasol.spec.ts"];
// Core-lane specs that bring a source's compose stack up and down while they run. Each stack is a
// Docker bridge network made and removed on the host, and Chromium aborts every request in flight
// when the host's interfaces change (net::ERR_NETWORK_CHANGED) -- in whichever worker's page is
// loading at that moment (neo4j-container.ts records the same effect). In run 37874182519, 32 of
// 99 failed attempts had a network change inside their own window against 2 of 181 passed ones.
// They are their own project, "core-provisioning", run with ONE worker after "core" has finished
// (ui-e2e-core.yml; `npm run test:e2e:core`): no other worker's page is loading while a network
// changes, and a provisioning spec's own pages load only after its stack is up.
const PROVISIONING_SPECS = [
  "**/source-to-query.spec.ts",
  "**/source-to-query-community-ext.spec.ts",
  "**/source-to-query-exasol.spec.ts",
  "**/source-to-query-generic-rdbms.spec.ts",
  "**/source-to-query-olap-lake.spec.ts",
  "**/source-to-query-streaming.spec.ts",
  // brings its own bench PostgreSQL up and down (REQ-2396, claim 4)
  "**/bench-setup-ui.spec.ts",
  // builds the retail and realcustomers demos' bundles, each served from a tier of its own (REQ-2010)
  "**/demo-tour-walk.spec.ts",
];
// The specs that add an AskAmerica (govdata) source. Its connector, a process of the backend's
// (pgwire-govdata), held 57-108% of a core for about four minutes of run 43781680787 while the
// govdata case and its retry ran; on the other worker a Great Expectations registration and the
// grpc_remote case, both passing step by step, reached their 120 s limits waiting for CPU (the same
// steps were two to three times faster in run 43775788692, where they did not run beside it). They
// run in "core-provisioning" too: one worker, so no other spec runs beside the connector.
const ASKAMERICA_SPECS = ["**/askamerica-*.spec.ts"];
// The same, for a case that shares its file with others: matched by title (govdata, in
// source-to-query-special-cases.spec.ts, whose other cases stay in "core").
const ASKAMERICA_TITLE_SPECS = ["**/source-to-query-special-cases.spec.ts"];
const ASKAMERICA_TITLES = /\bgovdata: source to query through the UI\b/;
// What "core-provisioning" leaves out of that file: every case but the govdata one. A project's
// grep reads "<project> <file> <describe ...> <test>", so the file's name is in it.
const ASKAMERICA_TITLE_SPECS_OTHER_CASES =
  /\bsource-to-query-special-cases\.spec\.ts (?!govdata: source to query through the UI\b)/;
// The same, for a case that shares its file with others: matched by title (druid, in
// source-to-query-olap-lake-trino.spec.ts).
const AMD64_ONLY_TITLES = /\bdruid: /;
const IS_AMD64 = process.arch === "x64";
// REQ-1922: the two-region demo spec owns its own servers (scripts/launch-demo-regions.sh --test),
// so it never uses the core backend. Excluded from every default project and run only via
// `--project regions-demo` (infra-features' CI lane). A skip would be a defect, so it is NOT gated by
// an env flag -- selecting the project IS the gate.
const REGIONS_SPECS = ["**/regions-demo.spec.ts"];
// The webServer array below is process-global: Playwright boots every entry for ANY run, whatever
// project is selected. The regions-demo project brings up its OWN two-region instance and addresses
// none of the core backends, so for a run that selects ONLY regions-demo those core/vite/demo
// servers are pure dead weight — and worse, the core DuckDB backend emits org_e2e MV-reclamation
// errors into the very log the maintainer reads when proving the demo. When regions-demo is the only
// project asked for, start no default webServers at all (the spec needs none).
const SELECTED_PROJECTS = process.argv.flatMap((a, i) =>
  a === "--project"
    ? [process.argv[i + 1]]
    : a.startsWith("--project=")
      ? [a.slice("--project=".length)]
      : [],
);
const ONLY_REGIONS_DEMO =
  SELECTED_PROJECTS.length > 0 && SELECTED_PROJECTS.every((p) => p === "regions-demo");
// global-setup.ts runs unconditionally (Playwright has one global setup, not one per project). When
// no default webServer is booted it has no core backend to PUT /admin/config to, so it must no-op.
if (ONLY_REGIONS_DEMO) process.env.PROVISA_E2E_ONLY_REGIONS = "1";
// The vault a source's password is stored in encrypts at rest, and the key is what authorizes
// reading it back (REQ-685/REQ-1695). This host has no OS keychain for the store to mint one in,
// so the key is supplied explicitly — exactly as every deployment that stores secrets must, and as
// every secrets-store suite does (tests/integration/test_secrets_store.py). A fixed value: these
// backends are torn down with their data directories, and nothing here is a real credential.
const E2E_ENCRYPTION_KEY = Buffer.from(Array.from({ length: 32 }, (_, i) => i + 1)).toString(
  "base64",
);

const LANE = process.env.PROVISA_E2E_LANE ?? "all";
if (!["core", "trino", "all"].includes(LANE)) {
  throw new Error(`PROVISA_E2E_LANE must be core|trino|all, got: ${LANE}`);
}
const RUNS_CORE = LANE === "core" || LANE === "all";
const RUNS_TRINO = LANE === "trino" || LANE === "all";
// Control-plane store (REQ-2014: PostgreSQL only). The core lane runs an embedded PostgreSQL per
// backend (provisa.core.control_plane_pg, the pgserver the demo and native tiers run) — no Docker,
// no compose project, no port discovery. The Trino lane cannot: Trino reaches the control plane
// over JDBC from inside its own container (PROVISA_ENGINE_CONTROL_PLANE_HOST below), which a
// server on a unix socket of this host cannot serve, so it uses the compose Postgres, and asking
// for the pair explicitly is an error rather than a silent downgrade.
const E2E_CONTROL_PLANE =
  process.env.PROVISA_E2E_CONTROL_PLANE ?? (LANE === "core" ? "embedded" : "postgres");
if (!["embedded", "postgres"].includes(E2E_CONTROL_PLANE)) {
  throw new Error(`PROVISA_E2E_CONTROL_PLANE must be embedded|postgres, got: ${E2E_CONTROL_PLANE}`);
}
if (RUNS_TRINO && E2E_CONTROL_PLANE === "embedded") {
  throw new Error(
    "PROVISA_E2E_CONTROL_PLANE=embedded cannot serve the Trino lane: Trino loads its catalog " +
      "specs over JDBC from inside its container and needs a networked control plane. Use " +
      "PROVISA_E2E_LANE=core, or run the Trino lane on postgres.",
  );
}
// Control-plane isolation: state.tenant_db scopes every org's tables/domains/relationships to a
// Postgres schema named org_<ORG_ID> on the SHARED control-plane database (provisa/core/models.py
// resolves org_id from this env var). Without an override the e2e backend lands in org_default —
// the same schema the dev backend (start-ui.sh) already writes to — and their two configs'
// differing `pets` table sources collide as a duplicate domain+table registration. A distinct
// ORG_ID isolates the e2e run to its own schema with zero new infrastructure.
const E2E_ORG_ID = process.env.PROVISA_E2E_ORG_ID ?? "e2e";
// Trino backend uses a separate data dir and org to avoid any state collision with the DuckDB backend.
const E2E_TRINO_DATA_DIR =
  process.env.PROVISA_E2E_TRINO_DATA_DIR ?? path.resolve(__dirname, "../.playwright-trino-data");
const E2E_TRINO_ORG_ID = process.env.PROVISA_E2E_TRINO_ORG_ID ?? "e2e_trino";

// The e2e backend must also boot from its own config file, not config/provisa.yaml (the
// shared dev config, auth.provider: basic — booting against it makes every admin call,
// including this harness's own config bootstrap, require credentials that don't exist
// yet). Seed an isolated writable copy from config/provisa-install.yaml (auth.provider:
// none) so PUT /admin/config below can run unauthenticated, matching a fresh install.
const E2E_CONFIG_PATH =
  process.env.PROVISA_E2E_CONFIG ?? path.resolve(E2E_DATA_DIR, "provisa.yaml");

// The per-worker backend table. Worker 0 keeps the original data dir, config path and org so a
// single-worker run and every env override (PROVISA_E2E_DATA_DIR, PROVISA_E2E_CONFIG,
// PROVISA_E2E_ORG_ID) behave exactly as before; workers 1..n-1 get siblings of them. The org
// differs per worker as well as the process, so the Postgres control plane (org_<id> schemas)
// isolates them too — on SQLite it is already file-per-dir.
// Only the core lane fans out. The Trino lane still boots one DuckDB backend — it serves the
// same UI these specs drive — but its two specs address TRINO_BACKEND_URL, and a second and
// third uvicorn would just compete for RAM with Trino's 7 GB limit on the CI runner.
const CORE_BACKENDS = Array.from({ length: RUNS_CORE ? E2E_WORKERS : 1 }, (_, i) => {
  const dataDir = i === 0 ? E2E_DATA_DIR : `${E2E_DATA_DIR}-w${i}`;
  return {
    worker: i,
    port: backendPort(i),
    dataDir,
    configPath: i === 0 ? E2E_CONFIG_PATH : path.resolve(dataDir, "provisa.yaml"),
    orgId: i === 0 ? E2E_ORG_ID : `${E2E_ORG_ID}_w${i}`,
  };
});
if (IS_RUNNER) {
  for (const b of CORE_BACKENDS) {
    fs.mkdirSync(path.dirname(b.configPath), { recursive: true });
    fs.copyFileSync(path.resolve(__dirname, "../config/provisa-install.yaml"), b.configPath);
    fs.appendFileSync(b.configPath, LIVE_MODEL_YAML);
  }
}
// Trino backend uses a minimal config (domains only, no pre-registered sources) so the
// TrinoPgBackedConnector PG-host networking requirement is not triggered at startup.
const E2E_TRINO_CONFIG_PATH =
  process.env.PROVISA_E2E_TRINO_CONFIG ?? path.resolve(E2E_TRINO_DATA_DIR, "provisa-trino.yaml");
if (RUNS_TRINO && IS_RUNNER) {
  fs.mkdirSync(path.dirname(E2E_TRINO_CONFIG_PATH), { recursive: true });
  fs.copyFileSync(
    path.resolve(__dirname, "../config/provisa-trino-e2e.yaml"),
    E2E_TRINO_CONFIG_PATH,
  );
}

// REQ-2396 claim 4, REQ-2400: a backend booted as a fresh install, for the setup-effort bench's
// admin-UI path (bench-setup-ui.spec.ts routes the UI to it with routeUiToFreshBackend). The core
// backends boot from provisa-install.yaml, the demo, which has domains on and its own tables; a fresh
// install has domains off and nothing registered. The config is provisa-control-plane-base.yaml:
// the install skeleton (provisa-install-base.yaml) minus its sample PostgreSQL source and the table
// and role that exist only for it (test_control_plane_base_config.py holds them to that difference),
// since this lane has no pet-store database for that source to reach. auth: none, as the setup
// wizard writes it for an install without sign-in. Its own 10-port block at 8980, below the Trino
// backend's 8990, its own data dir, control plane and org, and pgwire and minted-Flight blocks after
// the Trino backend's. Booted only for a run that can select core-provisioning, the project the
// spec is in (PROVISIONING_SPECS).
const E2E_FRESH_API_PORT = Number(process.env.PROVISA_E2E_FRESH_API_PORT ?? 8980);
const E2E_FRESH_DATA_DIR =
  process.env.PROVISA_E2E_FRESH_DATA_DIR ?? path.resolve(__dirname, "../.playwright-fresh-data");
const E2E_FRESH_CONFIG_PATH = path.resolve(E2E_FRESH_DATA_DIR, "provisa.yaml");
const RUNS_FRESH =
  RUNS_CORE && (SELECTED_PROJECTS.length === 0 || SELECTED_PROJECTS.includes("core-provisioning"));
if (RUNS_FRESH && IS_RUNNER) {
  fs.mkdirSync(E2E_FRESH_DATA_DIR, { recursive: true });
  fs.copyFileSync(
    path.resolve(__dirname, "../config/provisa-control-plane-base.yaml"),
    E2E_FRESH_CONFIG_PATH,
  );
}
process.env.PROVISA_E2E_FRESH_API_PORT = String(E2E_FRESH_API_PORT);

// global-setup.ts/global-teardown.ts run in this same process — exporting these lets
// them derive the backend URL from the single source of truth above instead of
// hardcoding it a second time.
process.env.PROVISA_E2E_API_PORT = String(E2E_API_PORT);
// The petstore mock the backend's petstore-api source reaches (PETSTORE_BASE_URL below): a spec
// that checks what a write left at the remote reads it there (e2e/coverage.ts PETSTORE_BASE_URL).
process.env.PROVISA_E2E_PETSTORE_PORT = String(E2E_PETSTORE_PORT);
// The countries stand-in a spec points an imported remote schema at (e2e/coverage.ts COUNTRIES_URL).
process.env.PROVISA_E2E_COUNTRIES_PORT = String(E2E_COUNTRIES_PORT);
// The full per-worker backend list, in worker order. global-setup bootstraps every entry;
// e2e/coverage.ts indexes it by TEST_PARALLEL_INDEX to pick the worker's own backend; and the
// Vite dev server reads it to route each proxied request to the backend named by the
// x-e2e-worker header the same fixture attaches.
process.env.PROVISA_E2E_BACKEND_PORTS = CORE_BACKENDS.map((b) => b.port).join(",");
// The orgs those backends run as, in the same worker order. global-setup seeds each org's roster
// (an expert or an author is PICKED from it — REQ-1592), and it must name the same org the backend
// on that port was started with, so the list is published here rather than re-derived there.
process.env.PROVISA_E2E_BACKEND_ORGS = CORE_BACKENDS.map((b) => b.orgId).join(",");
// Exported so global-setup can pre-warm the Vite dev server before workers start.
process.env.PROVISA_E2E_UI_PORT = String(E2E_UI_PORT);
// Exported so global-setup can bootstrap the Trino backend.
process.env.PROVISA_E2E_TRINO_API_PORT = String(E2E_TRINO_API_PORT);
process.env.PROVISA_E2E_TRINO_CONFIG = E2E_TRINO_CONFIG_PATH;
// Exported so global-setup knows whether a Trino backend exists to bootstrap.
process.env.PROVISA_E2E_LANE = LANE;

// The control-plane postgres (see E2E_ORG_ID comment above) is the shared `provisa`
// compose project's `postgres` service. Its host port is docker-assigned (`${PG_PORT:-5432}`
// in docker-compose.core.yml) and can drift from the literal 5432 default baked into
// ControlPlaneConfig (and from whatever stale value .env's PLATFORM_DATABASE_URL carries) —
// asking the running container is the single source of truth, so the e2e backend's env
// always overrides both URLs with it rather than duplicating a port number that can go stale.
function resolveControlPlanePort(): string {
  // Cache file: written on success so retry workers can load config even if the postgres
  // container is evicted by Docker VM memory pressure mid-run. The port is immutable for
  // the lifetime of a run (container binding is set at compose startup and never changes).
  const portCacheFile = path.resolve(E2E_DATA_DIR, "pg-port");
  // The cache is scoped to ONE run. The runner process discards any file an earlier run left
  // behind before its own resolve, because docker assigns the host port at compose startup: a
  // container that has since been recreated is listening somewhere else, and a stale file turns
  // "the postgres container is not running" into a backend that starts, dials a dead port, and
  // fails in startup_seed with a connection error naming a port nothing in this run ever chose.
  if (IS_RUNNER && fs.existsSync(portCacheFile)) fs.rmSync(portCacheFile);
  try {
    const output = execFileSync(
      "docker",
      [
        "compose",
        "-f",
        path.resolve(__dirname, "../docker-compose.core.yml"),
        "port",
        "postgres",
        "5432",
      ],
      { cwd: path.resolve(__dirname, ".."), encoding: "utf8" },
    ).trim();
    const port = output.split(":").pop();
    if (!port) {
      throw new Error(
        `Could not resolve control-plane postgres port from docker output: ${output}`,
      );
    }
    fs.writeFileSync(portCacheFile, port, "utf8");
    return port;
  } catch (err) {
    // Postgres container may have been evicted by Docker VM memory pressure mid-run.
    // Fall back to the cached port written at run start — the binding is immutable.
    if (fs.existsSync(portCacheFile)) {
      return fs.readFileSync(portCacheFile, "utf8").trim();
    }
    throw err;
  }
}

// Embedded control plane: a PostgreSQL of each backend's own, in its data dir (control-pg), on a
// unix socket. resolveControlPlanePort() is deliberately NOT called on this path: it shells out to
// `docker compose port` and throws when no daemon is running, which is the whole point of the lane.
//
// The database is dropped and recreated per run (control_plane_pg reset, then start), exactly as
// E2E_CONFIG_PATH is re-copied above: this is V1, there are no migrations, so a control plane left
// over from a run that predates a schema column fails every write. The lane bootstraps all of its
// state through global-setup's PUT /admin/config, so nothing is lost by starting empty. The server
// is persistent and its start idempotent, so every process that loads this config (the runner and
// each worker) reads the same socket back; global-teardown stops it.
// The federation engine's own materialize store (materialize.duckdb[.wal]) lives in every
// backend's dataDir REGARDLESS of which database backs the control plane (embedded or compose) —
// it is a separate concern from TENANT_DATABASE_URL/PLATFORM_DATABASE_URL below. A backend killed
// non-gracefully (SIGKILL, a crashed prior run) never checkpoints its WAL, and DuckDB replays the
// WHOLE accumulated WAL on the next open. Across repeated kills in the same dataDir that WAL only
// grows, eventually taking minutes (or, past a few hundred KB, effectively forever under load) to
// replay and making the backend accept connections (uvicorn is up) but never answer a single
// request — even /health — because the replay runs on the event loop thread before the app can
// serve anything. Originally only wired into the sqlite control-plane path; the postgres path
// (E2E_CONTROL_PLANE=postgres, e.g. --project=swap) called mkdirSync but never wiped this store,
// so repeated manual reruns against the same dataDir accumulated an unbounded WAL exactly as the
// sqlite path used to — reproduced live (152KB WAL, backend accepting TCP but answering nothing).
// A fresh run must start from a fresh store no matter which control plane it uses.
function wipeStaleMaterializeStore(dataDir: string): void {
  fs.mkdirSync(dataDir, { recursive: true });
  if (!IS_RUNNER) return;
  for (const f of fs.readdirSync(dataDir)) {
    if (/\.duckdb(\.wal|\.tmp)?$/.test(f)) fs.rmSync(path.join(dataDir, f));
  }
}

// A backend's own home, not local-dev's ~/.provisa (three-instance isolation; the same values
// tests/conftest.py forces for pytest): the MCP TLS certificates and the ops store follow
// PROVISA_HOME; licensing writes its trial anchors and high-water mark only under its sandbox
// (provisa/licensing/home.py), still reading the real trial clock; and the encryption master key
// is read from the keyring BEFORE PROVISA_ENCRYPTION_KEY (REQ-684, REQ-1802), so the OS keychain
// is swapped for the test key store, a file under PROVISA_DATA_DIR (tests/_memory_keyring.py).

function homeEnvFor(dataDir: string): Record<string, string> {
  return {
    PROVISA_HOME: dataDir,
    PROVISA_LICENSING_SANDBOX_DIR: path.resolve(dataDir, "licensing"),
    PYTHON_KEYRING_BACKEND: "tests._memory_keyring.MemoryKeyring",
  };
}

const embeddedControlPlaneDir = (dataDir: string) => path.join(dataDir, "control-pg");

function controlPlanePg(...args: string[]): string {
  return execFileSync(
    path.resolve(__dirname, "../.venv/bin/python"),
    ["-m", "provisa.core.control_plane_pg", ...args],
    { cwd: path.resolve(__dirname, ".."), encoding: "utf8" },
  );
}

function embeddedControlPlaneEnv(dataDir: string): Record<string, string> {
  wipeStaleMaterializeStore(dataDir);
  const cpDir = embeddedControlPlaneDir(dataDir);
  if (IS_RUNNER && fs.existsSync(cpDir)) controlPlanePg("reset", cpDir);
  const started = controlPlanePg("start", cpDir, "--init-sql", "db/init.sql");
  const host = /^PG_HOST=(.*)$/m.exec(started)?.[1];
  const port = /^PG_PORT=(\d+)$/m.exec(started)?.[1];
  const password = /^PG_PASSWORD=(.*)$/m.exec(started)?.[1];
  if (!host || !port || !password) {
    throw new Error(`embedded control plane in ${cpDir} did not report its address: ${started}`);
  }
  const url = `postgresql+psycopg://provisa:${password}@/provisa?host=${host}&port=${port}`;
  return { TENANT_DATABASE_URL: url, PLATFORM_DATABASE_URL: url };
}

function postgresControlPlaneEnv(dataDir: string, port: string): Record<string, string> {
  wipeStaleMaterializeStore(dataDir);
  const pgPassword = process.env.PROVISA_PG_PASSWORD;
  if (!pgPassword) throw new Error("PROVISA_PG_PASSWORD is not set (scripts/ci/test-store-env.sh)");
  const url = `postgresql+psycopg://provisa:${pgPassword}@localhost:${port}/provisa`;
  return { TENANT_DATABASE_URL: url, PLATFORM_DATABASE_URL: url };
}

// Only resolved on the Postgres path — the Trino webServer below also needs the raw port for
// PROVISA_ENGINE_CONTROL_PLANE_PORT, and that webServer only exists when the control plane is PG.
const pgPort = E2E_CONTROL_PLANE === "postgres" ? resolveControlPlanePort() : null;
// Once per data dir: backend 0's is also the one controlPlaneEnv names, and a second reset would
// drop the database the first start made.
const controlPlaneEnvs = new Map<string, Record<string, string>>();
const controlPlaneEnvFor = (dataDir: string) => {
  let env = controlPlaneEnvs.get(dataDir);
  if (env === undefined) {
    env =
      pgPort === null ? embeddedControlPlaneEnv(dataDir) : postgresControlPlaneEnv(dataDir, pgPort);
    controlPlaneEnvs.set(dataDir, env);
  }
  return env;
};
const controlPlaneEnv = controlPlaneEnvFor(E2E_DATA_DIR);
// Each embedded control plane is stopped after the backend on it. Playwright tears its webServers
// down after globalTeardown, in the reverse of their order: stopped by globalTeardown, a control
// plane went while its backend still ran, whose replica housekeeping then failed on the gone socket
// (run 43995449668). These entries come first in the webServer list, so they go last: each waits,
// and on the SIGTERM of its graceful shutdown stops its control plane and exits. None on the compose
// Postgres, which is not the run's to stop.
const embeddedControlPlaneStops =
  pgPort === null
    ? [...CORE_BACKENDS, ...(RUNS_FRESH ? [{ dataDir: E2E_FRESH_DATA_DIR }] : [])].map((b) => ({
        command:
          `cd .. && trap '.venv/bin/python -m provisa.core.control_plane_pg stop ` +
          `"${embeddedControlPlaneDir(b.dataDir)}"; exit' TERM; while :; do sleep 60 & wait $!; done`,
        gracefulShutdown: { signal: "SIGTERM" as const, timeout: 60000 },
      }))
    : [];

export default defineConfig({
  globalSetup: "./e2e/global-setup.ts",
  globalTeardown: "./e2e/global-teardown.ts",
  testDir: "./e2e",
  testMatch: /[/\\][^.][^/\\]*\.spec\.ts$/,
  // 30s did not cover this lane's real costs on a CI runner, and the misses were not stalls. In run
  // 32183296339 an unlabelled MATCH — which by definition fans out over every registered label —
  // measured 21.9s, 24.5s and 25.9s in cypher-api.spec.ts, and metrics-detail-edit's registerFact
  // beforeAll took 19.3s; every one sat inside a 30s budget, so the fourth unlabelled MATCH timed
  // out twice on a 4s margin and the beforeAll blew its hook budget. Work that measures in the
  // 20-27s band needs a budget above it, not a retry. Individual specs still narrow this with
  // test.setTimeout where they know their own cost.
  timeout: 90000,
  retries: 1,
  // Pinned to the number of backends started above: a worker with no backend of its own would
  // have to share one, which is the isolation defect this layout exists to remove. Playwright's
  // default (half the cores) is what put six workers behind one backend.
  workers: CORE_BACKENDS.length,
  use: {
    baseURL: `http://localhost:${E2E_UI_PORT}`,
    headless: true,
    // In CI a failed test keeps its trace (network, console, DOM at each step) in the report
    // artifact, for a failure whose error alone does not say which request it waited on.
    trace: process.env.CI ? "retain-on-failure" : "off",
    // The 3D views (three.js) need a WebGL context. CI runners have no GPU, and Chromium no longer
    // falls back to its software renderer unasked, so SwiftShader is requested by name.
    // The page itself is composited in software (--disable-gpu-compositing): composited through
    // SwiftShader GL, every frame the trace's screencast reads back cost the GPU process 89% of a
    // runner core on average across the core lane, static pages included (run 42187604573). The
    // same animating page, traced, measured 634% (SwiftShader GL) against 23% (software) of the GPU
    // process on a 10-core laptop; WebGL canvases are still drawn by SwiftShader and reach the page.
    launchOptions: {
      args: ["--use-angle=swiftshader", "--enable-unsafe-swiftshader", "--disable-gpu-compositing"],
    },
  },
  webServer: ONLY_REGIONS_DEMO
    ? []
    : [
        ...embeddedControlPlaneStops,
        {
          command: "npm run dev",
          port: E2E_UI_PORT,
          env: {
            PROVISA_UI_PORT: String(E2E_UI_PORT),
            PROVISA_API_PORT: String(E2E_API_PORT),
            // One Vite server for all workers, but its proxy picks the backend per request from the
            // x-e2e-worker header (see vite.config.ts). N dev servers would be the alternative and
            // would cost N × this heap.
            PROVISA_E2E_BACKEND_PORTS: CORE_BACKENDS.map((b) => b.port).join(","),
            // Increase Vite's Node.js heap: 6 concurrent workers loading the full React app
            // bundle (Monaco, Cytoscape, Istanbul-instrumented sources) can OOM the default
            // 1.5 GB heap, crashing the dev server mid-run.
            NODE_OPTIONS: "--max-old-space-size=4096",
          },
          reuseExistingServer: !process.env.CI,
          timeout: 30000,
        },
        {
          command: `bash -c 'cd .. && exec .venv/bin/uvicorn server:app --app-dir demo/graphql_server --host 0.0.0.0 --port ${E2E_GRAPHQL_DEMO_PORT}'`,
          url: `http://localhost:${E2E_GRAPHQL_DEMO_PORT}/graphql?query=%7B__typename%7D`,
          reuseExistingServer: !process.env.CI,
          timeout: 15000,
        },
        {
          command: `bash -c 'cd .. && exec .venv/bin/uvicorn server:app --app-dir demo/petstore_server --host 0.0.0.0 --port ${E2E_PETSTORE_PORT}'`,
          url: `http://localhost:${E2E_PETSTORE_PORT}/api/v3/pet/findByStatus?status=available`,
          reuseExistingServer: !process.env.CI,
          timeout: 15000,
        },
        {
          command: `bash -c 'cd .. && exec .venv/bin/uvicorn server:app --app-dir tests/fixtures/countries_api --host 0.0.0.0 --port ${E2E_COUNTRIES_PORT}'`,
          url: `http://localhost:${E2E_COUNTRIES_PORT}/graphql?query=%7B__typename%7D`,
          reuseExistingServer: !process.env.CI,
          timeout: 15000,
        },
        ...CORE_BACKENDS.map((b) => ({
          command: `bash -c 'cd .. && exec .venv/bin/uvicorn main:app --host 0.0.0.0 --port ${b.port}'`,
          url: `http://localhost:${b.port}/health`,
          env: {
            GRPC_PORT: String(b.port + 1),
            FLIGHT_PORT: String(b.port + 2),
            PROVISA_BOLT_PORT: String(b.port + 3),
            PROVISA_MCP_PORT: String(b.port + 4),
            PROVISA_PGWIRE_PORT: String(b.port + 5),
            PROVISA_PGWIRE_PORTS: pgwirePorts(b.worker),
            // REQ-2226: the minted-token listener a code command's tables are read over, the last
            // port of the backend's own block (code-resolver-incremental.spec.ts builds a set).
            PROVISA_MINTED_PGWIRE_PORT: String(b.port + 9),
            // REQ-2226: a Python code source reads its tables over a Flight listener minted per call.
            PROVISA_MINTED_FLIGHT_PORT: String(mintedFlightPort(b.worker)),
            PROVISA_MINTED_FLIGHT_PORTS: String(MINTED_FLIGHT_PER_WORKER),
            PROVISA_DATA_DIR: b.dataDir,
            // Its own trace folder, not ~/.provisa/telemetry (local-dev's): every backend compacts
            // its folder each minute, and four sharing one compacted each other's files.
            PROVISA_TELEMETRY_DIR: path.resolve(b.dataDir, "telemetry"),
            PROVISA_CONFIG: b.configPath,
            ORG_ID: b.orgId,
            GRAPHQL_DEMO_URL: `http://localhost:${E2E_GRAPHQL_DEMO_PORT}/graphql`,
            PETSTORE_BASE_URL: `http://localhost:${E2E_PETSTORE_PORT}/api/v3`,
            PROVISA_ENCRYPTION_KEY: E2E_ENCRYPTION_KEY,
            PROVISA_PUBLIC_URL: E2E_PUBLIC_URL,
            ...homeEnvFor(b.dataDir),
            // Each backend's DuckDB engines: their own default is most of the host's memory, and on
            // the 16 GB runner they share it with the demo sources, the browser and the other
            // backends (run 40115205350's provisioning job ran out with this server at 2.1 GB).
            PROVISA_ENGINE_DUCKDB_MEMORY_LIMIT: String(2 * 1024 ** 3),
            ...controlPlaneEnvFor(b.dataDir),
          },
          reuseExistingServer: !process.env.CI,
          // All CORE_BACKENDS boot at once and each one stands up its own flight/MinIO/results
          // infra, so the slowest backend's startup grows with the worker count — that phase alone
          // measured 25s of the 30s budget on a 4-worker run. The budget scales with the fleet
          // instead of being a fixed number that a wider lane silently outgrows.
          // A single-worker run measured a cold boot of 18-30 s on this code (infra: flight/minio/results
          // alone is 12-16 s), which sat on the 30 s line and timed out; the floor keeps a local
          // one-worker run inside the budget a four-worker CI run always had.
          // That 18-30 s figure is out of date. Across 84 single-worker CI boots of the core lane on
          // 2026-12-21, the lifespan alone (begin to "prod-baseline") took 30-77 s, median 57 s. The
          // runner adds about 14 s of import before the lifespan begins and about 3 s of listeners
          // after it. Run 50819214983 (shard 1/2) needed about 94 s from launch to /health and
          // missed the old 90 s floor by 4 s. Runs 50812837388, 50798599752, 50732798876 and
          // 50730801980 failed the same way. Their phases were uniformly about 1.5x slower than a
          // passing run's, so the cause was a slower runner, not a regression in any one phase.
          // A 180 s floor is about twice the worst launch-to-ready time observed.
          timeout: Math.max(180000, 30000 * CORE_BACKENDS.length),
        })),
        // The fresh-install backend (E2E_FRESH_API_PORT above): the core backends' environment, on
        // its own ports, data dir, config, org and control plane.
        ...(RUNS_FRESH
          ? [
              {
                command: `bash -c 'cd .. && exec .venv/bin/uvicorn main:app --host 0.0.0.0 --port ${E2E_FRESH_API_PORT}'`,
                url: `http://localhost:${E2E_FRESH_API_PORT}/health`,
                env: {
                  GRPC_PORT: String(E2E_FRESH_API_PORT + 1),
                  FLIGHT_PORT: String(E2E_FRESH_API_PORT + 2),
                  PROVISA_BOLT_PORT: String(E2E_FRESH_API_PORT + 3),
                  PROVISA_MCP_PORT: String(E2E_FRESH_API_PORT + 4),
                  PROVISA_PGWIRE_PORT: String(E2E_FRESH_API_PORT + 5),
                  PROVISA_PGWIRE_PORTS: pgwirePorts(E2E_WORKERS + 1),
                  PROVISA_MINTED_PGWIRE_PORT: String(E2E_FRESH_API_PORT + 9),
                  PROVISA_MINTED_FLIGHT_PORT: String(mintedFlightPort(E2E_WORKERS + 1)),
                  PROVISA_MINTED_FLIGHT_PORTS: String(MINTED_FLIGHT_PER_WORKER),
                  PROVISA_DATA_DIR: E2E_FRESH_DATA_DIR,
                  PROVISA_TELEMETRY_DIR: path.resolve(E2E_FRESH_DATA_DIR, "telemetry"),
                  PROVISA_CONFIG: E2E_FRESH_CONFIG_PATH,
                  ORG_ID: "e2e_fresh",
                  PROVISA_ENCRYPTION_KEY: E2E_ENCRYPTION_KEY,
                  PROVISA_PUBLIC_URL: E2E_PUBLIC_URL,
                  ...homeEnvFor(E2E_FRESH_DATA_DIR),
                  PROVISA_ENGINE_DUCKDB_MEMORY_LIMIT: String(2 * 1024 ** 3),
                  ...controlPlaneEnvFor(E2E_FRESH_DATA_DIR),
                },
                reuseExistingServer: !process.env.CI,
                timeout: 90000,
              },
            ]
          : []),
        // Trino-backed backend for sharepoint/splunk tests.  sharepoint/splunk require
        // TrinoBackend.register_source() to create a Trino catalog; NativeBackend (DuckDB) is a
        // no-op so the schema dropdown never populates.  A minimal config (domains only, no
        // pre-registered sources) avoids TrinoPgBackedConnector startup failures (that connector
        // requires PG_HOST resolvable from inside the Trino Docker container).
        //
        // Declared only when the Trino lane runs: booting a Trino-engine backend costs a cold JVM
        // and a compose stack, and the core lane's specs never address it.
        ...(RUNS_TRINO
          ? [
              {
                command: `bash -c 'cd .. && exec .venv/bin/uvicorn main:app --host 0.0.0.0 --port ${E2E_TRINO_API_PORT}'`,
                url: `http://localhost:${E2E_TRINO_API_PORT}/health`,
                env: {
                  GRPC_PORT: String(E2E_TRINO_GRPC_PORT),
                  FLIGHT_PORT: String(E2E_TRINO_FLIGHT_PORT),
                  PROVISA_BOLT_PORT: String(E2E_TRINO_BOLT_PORT),
                  PROVISA_MCP_PORT: String(E2E_TRINO_MCP_PORT),
                  PROVISA_PGWIRE_PORT: String(E2E_TRINO_PGWIRE_PORT),
                  // The block after the core workers' last: its pgwire servers are its own too.
                  PROVISA_PGWIRE_PORTS: pgwirePorts(E2E_WORKERS),
                  PROVISA_DATA_DIR: E2E_TRINO_DATA_DIR,
                  PROVISA_TELEMETRY_DIR: path.resolve(E2E_TRINO_DATA_DIR, "telemetry"),
                  PROVISA_CONFIG: E2E_TRINO_CONFIG_PATH,
                  ORG_ID: E2E_TRINO_ORG_ID,
                  GRAPHQL_DEMO_URL: `http://localhost:${E2E_GRAPHQL_DEMO_PORT}/graphql`,
                  PETSTORE_BASE_URL: `http://localhost:${E2E_PETSTORE_PORT}/api/v3`,
                  PROVISA_ENCRYPTION_KEY: E2E_ENCRYPTION_KEY,
                  PROVISA_PUBLIC_URL: E2E_PUBLIC_URL,
                  ...homeEnvFor(E2E_TRINO_DATA_DIR),
                  PROVISA_ENGINE: "trino",
                  // Trino runs inside Docker; "localhost" in the app's control-plane URL resolves to the
                  // Trino container itself, not the host. These vars make engine_visible_address()
                  // (trino_system_catalogs.py) substitute an address Trino can actually dial. Both
                  // containers come from docker-compose.core.yml and share its default network, so the
                  // compose service name and the CONTAINER port are the address — not the host gateway and
                  // the published port. host.docker.internal does not resolve on a Linux runner at all,
                  // which is why CI failed with "Failed to connect: jdbc:postgresql://host.docker.internal".
                  // Same values tests/conftest.py and tests/integration/isolated_server.py already export.
                  PROVISA_ENGINE_CONTROL_PLANE_HOST: "postgres",
                  PROVISA_ENGINE_CONTROL_PLANE_PORT: "5432",
                  // Same split for the object store: the app dials MinIO on a host-published port, while
                  // the Iceberg `otel` catalog spec is dialed by Trino from inside the compose network.
                  // Without this, seed_ops_trino's CREATE TABLE spends ~163 s retrying
                  // s3://provisa-otel/... against a localhost:9000 that does not exist in Trino's
                  // container, then fails ICEBERG_FILESYSTEM_ERROR and blows the 300 s webServer budget.
                  PROVISA_ENGINE_OTEL_S3_ENDPOINT: "http://minio:9000",
                  // REQ-1730: delta_lake/iceberg catalogs need a Hive Thrift metastore Trino can dial
                  // from inside the compose network — same split as PROVISA_ENGINE_CONTROL_PLANE_HOST
                  // above. docker-compose.core.yml's hive-metastore service is the shared metastore
                  // TrinoIcebergConnector/TrinoDeltaLakeConnector's post_create registers each fixture
                  // table into (trino_connectors.py).
                  PROVISA_ENGINE_LAKEHOUSE_METASTORE_HOST: "hive-metastore",
                  PROVISA_ENGINE_LAKEHOUSE_METASTORE_PORT: "9083",
                  // The SharePoint catalog enumerates its schemas through the Microsoft Graph REST API, and
                  // the spec budgets 240 s for that. The default query_max_execution_time is 120 s, so Trino
                  // killed every enumeration with EXCEEDED_TIME_LIMIT before it could return; catalog_cache
                  // retried on the same 120 s ceiling for the whole 600 s test, and the schema dropdown
                  // never populated.
                  PROVISA_ENGINE_QUERY_TIMEOUT: "300",
                  ...controlPlaneEnv,
                },
                reuseExistingServer: !process.env.CI,
                // Trino backend startup includes register_system_catalogs() which executes
                // DROP + CREATE CATALOG for each system catalog via Trino JDBC — each round
                // trip can take 10-30 s on a cold Trino JVM. 300 s gives headroom for 3 catalogs
                // × 2 ops × 30 s plus seed_ops_trino() Iceberg DDL on a cold JIT.
                timeout: 300000,
              },
            ]
          : []),
      ],
  // The lane split is expressed as projects so `--project=core` / `--project=trino` selects it
  // per-run, while PROVISA_E2E_LANE controls which servers get booted for it. TRINO_SPECS is the
  // exhaustive list of specs that address the Trino backend (they import TRINO_BACKEND_URL from
  // ./coverage); everything else runs on the DuckDB backend and belongs to core.
  projects: [
    ...(RUNS_CORE
      ? [
          {
            name: "core",
            testIgnore: [
              ...TRINO_SPECS,
              ...SWAP_SPECS,
              ...REGIONS_SPECS,
              ...PROVISIONING_SPECS,
              ...ASKAMERICA_SPECS,
              ...WAREHOUSE_SPECS,
              ...(IS_AMD64 ? [] : AMD64_ONLY_SPECS),
            ],
            grepInvert: [WAREHOUSE_TITLES, ASKAMERICA_TITLES],
            // Reduced motion: no 3D stage turns while a spec reads its page, and a camera jumps
            // where it would fly (profile3d/baseScene.ts). CI draws WebGL in software, and a stage
            // turning for a whole test held SwiftShader's GPU process at most of a core.
            use: { contextOptions: { reducedMotion: "reduce" as const } },
          },
          {
            // Run with --workers=1 (see PROVISIONING_SPECS and ASKAMERICA_SPECS).
            name: "core-provisioning",
            testMatch: [...PROVISIONING_SPECS, ...ASKAMERICA_SPECS, ...ASKAMERICA_TITLE_SPECS],
            testIgnore: IS_AMD64 ? [] : AMD64_ONLY_SPECS,
            grepInvert: ASKAMERICA_TITLE_SPECS_OTHER_CASES,
            use: { contextOptions: { reducedMotion: "reduce" as const } },
          },
          {
            // Maintainer 2026-10-29: the live warehouses, nightly only (see WAREHOUSE_SPECS).
            // Every case of the cloud-warehouse spec, and the google_sheets case of the special-cases one.
            name: "warehouse",
            testMatch: [...WAREHOUSE_SPECS, ...WAREHOUSE_TITLE_SPECS],
            grep: new RegExp(
              `\\bcloud warehouse sources through the UI\\b|${WAREHOUSE_TITLES.source}`,
            ),
            use: { contextOptions: { reducedMotion: "reduce" as const } },
          },
        ]
      : []),
    ...(RUNS_TRINO
      ? [
          {
            name: "trino",
            testMatch: TRINO_SPECS,
            ...(IS_AMD64 ? {} : { grepInvert: AMD64_ONLY_TITLES }),
          },
        ]
      : []),
    // REQ-1922: selected explicitly with `--project regions-demo`; the spec brings up its own
    // two-region instance, so it does not use the default webServer/backends.
    { name: "regions-demo", testMatch: REGIONS_SPECS },
    // Requires RUNS_TRINO (the Trino webServer + its shared-org env overrides) exactly like the
    // "trino" project does — it is a separate project only so a routine core/trino run never
    // selects it by accident. See engine-swap.spec.ts's module doc for the invocation.
    ...(RUNS_TRINO ? [{ name: "swap", testMatch: SWAP_SPECS }] : []),
  ],
});
