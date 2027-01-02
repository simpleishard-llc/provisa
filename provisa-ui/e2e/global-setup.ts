// Copyright (c) 2026 Kenneth Stott
// Canary: 3f3483dc-d197-4627-8a8f-f3d2b1485276
// Canary: placeholder
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.

import * as fs from "fs";
import * as path from "path";
import { fileURLToPath } from "url";

import { LIVE_MODEL_YAML } from "./liveModel";
import { startDemoSources } from "./demo-source-containers";
import { resolveNeededSources } from "./resolve-needed-sources";
import { warmViteModuleGraph } from "./warm-vite";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const CONFIG_PATH = path.resolve(__dirname, "../../config/provisa-install.yaml");
const SNAPSHOT_PATH = CONFIG_PATH + ".snapshot";
// One backend per Playwright worker — see playwright.config.ts. Every one of them boots empty and
// has to be bootstrapped here; a worker whose backend never got its config would see no tables at
// all. The list is published by playwright.config.ts, which runs in this same process.
const BACKEND_URLS = (process.env.PROVISA_E2E_BACKEND_PORTS ?? "8901")
  .split(",")
  .map((port) => `http://localhost:${port}`);
// The org each of those backends runs as, in the same worker order — published by
// playwright.config.ts alongside the port list.
const BACKEND_ORGS = (process.env.PROVISA_E2E_BACKEND_ORGS ?? "e2e").split(",");
// The person the glossary spec attaches to a term. REQ-1592 made experts and authors PICKED from
// the org's roster rather than typed, so a term cannot be attributed to nobody — which means an org
// whose roster is empty offers no one to pick. A fresh e2e org has no members at all, so the
// roster is seeded here, once per backend, before any spec opens the picker.
const ROSTER_MEMBER = "jane.doe";
// Use 127.0.0.1 explicitly — Node.js resolves `localhost` to ::1 on this platform
// but the Vite dev server binds to 127.0.0.1 (IPv4) only.
const UI_URL = `http://127.0.0.1:${process.env.PROVISA_E2E_UI_PORT ?? "3901"}`;
// Trino backend (sharepoint/splunk tests) — PROVISA_E2E_TRINO_CONFIG is set by playwright.config.ts.
const TRINO_BACKEND_URL = `http://localhost:${process.env.PROVISA_E2E_TRINO_API_PORT ?? "8990"}`;
const TRINO_CONFIG_PATH =
  process.env.PROVISA_E2E_TRINO_CONFIG ??
  path.resolve(__dirname, "../../.playwright-trino-data/provisa-trino.yaml");

/** PUT /admin/config with connection-level retry.
 *
 * Rationale: Playwright's webServer waits for GET /health to return 200, which
 * happens as soon as uvicorn starts accepting connections — before all async
 * startup tasks (OTel, Flight, pgwire, config load) complete. The first heavy
 * request arrives in that narrow window and the kernel drops the connection
 * ("other side closed" / ECONNRESET). Retrying a few times with a brief delay
 * bridges that window without masking real HTTP-level errors (4xx/5xx).
 */
async function putAdminConfig(url: string, body: string): Promise<Response> {
  const RETRIES = 5;
  const DELAY_MS = 3000;
  const failures: string[] = [];
  for (let attempt = 1; attempt <= RETRIES; attempt++) {
    try {
      const res = await fetch(url, {
        method: "PUT",
        headers: { "Content-Type": "application/yaml" },
        body,
      });
      return res; // HTTP response received (may be non-2xx — caller checks)
    } catch (err) {
      failures.push(`attempt ${attempt}: ${connectionFailure(err)}`);
      if (attempt === RETRIES) {
        // Node's "fetch failed" names neither the address nor the cause; this does.
        throw new Error(`PUT ${url} never got a response: ${failures.join("; ")}`, {
          cause: err,
        });
      }
      await new Promise((r) => setTimeout(r, DELAY_MS));
    }
  }
  throw new Error("unreachable");
}

/** What a failed fetch actually hit: undici wraps the socket error (one per address tried, in an
 * AggregateError for a name that resolves to several) under ``cause``. */
function connectionFailure(err: unknown): string {
  const cause = (err as { cause?: unknown }).cause as
    | {
        code?: string;
        message?: string;
        errors?: { code?: string; address?: string; port?: number }[];
      }
    | undefined;
  if (cause?.errors?.length) {
    return cause.errors
      .map((e) => `${e.code ?? "?"} ${e.address ?? ""}:${e.port ?? ""}`)
      .join(", ");
  }
  return `${cause?.code ?? ""} ${cause?.message ?? String(err)}`.trim();
}

/** Bring one worker's backend from a bare uvicorn to a queryable, warmed-up instance. */
async function bootstrapBackend(BACKEND_URL: string, yaml: string, orgId: string) {
  const res = await putAdminConfig(`${BACKEND_URL}/admin/config`, yaml);
  if (!res.ok) {
    throw new Error(`Config reload failed: ${res.status} ${await res.text()}`);
  }

  // Ensure the setup wizard will not block page tests: if needs_setup=true, run the
  // setup endpoint to create the initial admin user.  The config already contains
  // auth.provider = basic, so POST /setup with provider=basic completes the flow.
  const statusRes = await fetch(`${BACKEND_URL}/setup/status`);
  if (statusRes.ok) {
    const status = (await statusRes.json()) as { needs_setup: boolean };
    if (status.needs_setup) {
      const setupRes = await fetch(`${BACKEND_URL}/setup`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          provider: "basic",
          mode: "single",
          admin_username: "admin",
          admin_password: "admin",
        }),
      });
      if (!setupRes.ok && setupRes.status !== 409) {
        // 409 = user already exists; treat as success
        throw new Error(`Setup failed: ${setupRes.status} ${await setupRes.text()}`);
      }
    }
  }

  // Seed the org roster (see ROSTER_MEMBER). The endpoint is an upsert on (org_id, user_id), so a
  // re-run against a data dir that survived an earlier run adds nothing and still succeeds.
  const memberRes = await fetch(`${BACKEND_URL}/admin/orgs/${orgId}/members`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ user_id: ROSTER_MEMBER }),
  });
  if (!memberRes.ok) {
    throw new Error(
      `Seeding org ${orgId}'s roster failed: ${memberRes.status} ${await memberRes.text()}`,
    );
  }

  // Wait for schema to rebuild (graph-schema endpoint reflects PetStore tables)
  for (let i = 0; i < 20; i++) {
    await new Promise((r) => setTimeout(r, 500));
    const schema = await fetch(`${BACKEND_URL}/data/graph-schema`).then((r) => r.json());
    const labels: string[] = (schema.node_labels ?? []).map((n: { label: string }) => n.label);
    if (labels.some((l) => l.startsWith("PetStore:"))) break;
    if (i === 19)
      throw new Error("Schema did not rebuild with PetStore labels after config reload");
  }

  // Warm up DuckDB before tests run.  graph-show-children and graph-query-panel-height both
  // run Cypher queries against PetStore tables on page load.  DuckDB's first query against
  // a cold SQLite-backed source takes 30-90 s (file scan + materialisation).  When multiple
  // workers run these specs concurrently that cold query blocks the Python event loop, starving
  // auth GraphQL calls the other tests need, causing timeouts.  Running sequential warm-up
  // queries here — before any test clock starts — ensures the DuckDB page cache is hot for
  // all subsequent specs.
  //
  // Inquiries: used by graph-show-children and graph-query-panel-height queries on page load.
  const warmRes = await fetch(`${BACKEND_URL}/data/cypher`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ query: "MATCH (n:PetStore:Inquiries) RETURN n LIMIT 5", variables: {} }),
  });
  if (!warmRes.ok) {
    throw new Error(`DuckDB warm-up query failed: ${warmRes.status} ${await warmRes.text()}`);
  }

  // Pets: used by graph-show-children "Show children" operation which fetches HAS_PETS relations,
  // and by graph-query-panel-height which runs OPTIONAL MATCH (a:Inquiries)-[:HAS_PETS]->(b:Pets).
  // Pets and Inquiries are different materialisations even though they share the same SQLite source.
  const petsWarmRes = await fetch(`${BACKEND_URL}/data/cypher`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ query: "MATCH (n:PetStore:Pets) RETURN n LIMIT 5", variables: {} }),
  });
  if (!petsWarmRes.ok) {
    throw new Error(
      `Pets DuckDB warm-up query failed: ${petsWarmRes.status} ${await petsWarmRes.text()}`,
    );
  }

  // Warm up the Shelter domain too — cypher-variable-length-path and cypher-impute-edges
  // run cross-source queries early in the test suite. Without this warm-up, the first
  // query against a cold Shelter source can take 30-90 s, triggering the 30 s Playwright
  // test timeout.
  const shelterWarmRes = await fetch(`${BACKEND_URL}/data/cypher`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ query: "MATCH (n:Shelter:Employees) RETURN n LIMIT 5", variables: {} }),
  });
  if (!shelterWarmRes.ok) {
    throw new Error(
      `Shelter DuckDB warm-up query failed: ${shelterWarmRes.status} ${await shelterWarmRes.text()}`,
    );
  }
}

export default async function globalSetup() {
  // REQ-1922: the regions-demo project brings up its own two-region instance and boots no default
  // webServer (playwright.config.ts). There is no core backend to bootstrap, so this global setup
  // has nothing to do — and attempting the PUT /admin/config would fail with ECONNREFUSED.
  if (process.env.PROVISA_E2E_ONLY_REGIONS === "1") return;
  // Start exactly the shared-stack containers this invocation's own spec-file arguments
  // actually need — see resolve-needed-sources.ts.
  // PROVISA_E2E_SKIP_SHARED_SOURCES=1 forces it to empty regardless, for a case the resolver
  // can't see through (e.g. a custom testMatch pattern with no positional file arg).
  const forceSkip = process.env.PROVISA_E2E_SKIP_SHARED_SOURCES === "1";
  const needed = forceSkip ? { sources: [] } : resolveNeededSources();
  if (process.env.PROVISA_E2E_LANE !== "trino" && needed.sources.length > 0) {
    startDemoSources(needed.sources);
  }

  const installYaml = fs.readFileSync(CONFIG_PATH, "utf8");
  // What teardown puts back: the install config as it is, never the e2e additions below.
  fs.writeFileSync(SNAPSHOT_PATH, installYaml);
  // The install config, with the live model the e2e chat reaches (liveModel.ts).
  const yaml = installYaml + LIVE_MODEL_YAML;
  // In parallel: the bootstrap is dominated by each backend's cold DuckDB warm-up queries
  // (30-90 s apiece), and they are separate processes on separate data dirs with nothing to
  // serialise on. Serially this would add minutes to every run's fixed cost.
  await Promise.all(BACKEND_URLS.map((url, i) => bootstrapBackend(url, yaml, BACKEND_ORGS[i])));

  // Bootstrap the Trino-backed backend (sharepoint/splunk tests).  It uses a minimal
  // config (domains only, no pre-registered sources) so TrinoPgBackedConnector is never
  // invoked at startup.  No DuckDB warm-up needed — the Trino backend has no sqlite tables.
  // The minimal config was already written to TRINO_CONFIG_PATH by playwright.config.ts.
  // Skipped in the core lane, where playwright.config.ts declares no Trino webServer at all —
  // there is nothing listening on TRINO_BACKEND_URL to configure.
  if (process.env.PROVISA_E2E_LANE !== "core") {
    const trinoYaml = fs.readFileSync(TRINO_CONFIG_PATH, "utf8");
    const trinoRes = await putAdminConfig(`${TRINO_BACKEND_URL}/admin/config`, trinoYaml);
    if (!trinoRes.ok) {
      throw new Error(
        `Trino backend config reload failed: ${trinoRes.status} ${await trinoRes.text()}`,
      );
    }
  }

  // Pre-warm the Vite dev server: every module of the app is fetched once, here, before any
  // worker starts (warm-vite.ts). Fetching the page alone transforms nothing -- index.html only
  // names /src/main.tsx -- and left the whole graph to the first test of each worker: run
  // 43860857546, 42 s of a 120 s test before its first click, beside the same on the other worker.
  const warmStart = Date.now();
  const warmed = await warmViteModuleGraph(UI_URL, ["/@vite/client", "/src/main.tsx"]);
  console.log(
    `[global-setup] Vite dev server warmed: ${warmed} modules in ` +
      `${((Date.now() - warmStart) / 1000).toFixed(1)} s`,
  );
}
