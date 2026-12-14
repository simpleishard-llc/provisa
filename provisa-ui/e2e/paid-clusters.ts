// Copyright (c) 2026 Kenneth Stott
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// The paid clusters the engine-swap specs make for themselves and delete after (maintainer
// 2026-11-10, "Paid cloud resources"): Redshift Serverless and Azure Synapse.

import { execFileSync } from "node:child_process";
import path from "node:path";
import { fileURLToPath } from "node:url";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../..");
const PYTHON = path.join(ROOT, ".venv", "bin", "python");
// redshift: unlike snowflake/databricks/bigquery/fabric (standing accounts, never provisioned by
// this harness), Redshift Serverless is AWS-only and billable — `scripts/redshift_e2e.py` bridges
// `tests/integration/redshift_cluster.py`'s pytest-scoped provision/teardown fixture into two
// plain CLI calls this harness can make from beforeAll/afterAll (see that script's own module doc
// for why a bridge, not a second implementation).
const REDSHIFT_E2E_SCRIPT = path.join(ROOT, "scripts", "redshift_e2e.py");
// synapse: same ephemeral/billable-cloud shape as redshift above — Azure-only, self-provisioned
// and torn down per run (tests/integration/synapse_provision.py's own module doc: "unlike every
// self-provisioning source... it cannot live in docker-compose and must not be left standing
// between runs"). scripts/synapse_e2e.py bridges that pytest-generator-shaped fixture into two
// plain CLI calls the same way redshift_e2e.py bridges redshift_cluster.py.
const SYNAPSE_E2E_SCRIPT = path.join(ROOT, "scripts", "synapse_e2e.py");

export interface RedshiftConnection {
  host: string;
  port: number;
  database: string;
  user: string;
  password: string;
}

/** Provisions (or tears down) the ephemeral Redshift Serverless workgroup via
 * `scripts/redshift_e2e.py` — see that script's own module doc. `up`'s stdout is the connection
 * JSON; `down` is always safe to call (a no-op if `up` never ran or already tore down). */
export function provisionRedshift(cmd: "up" | "down"): RedshiftConnection | undefined {
  if (cmd === "down") {
    try {
      execFileSync(PYTHON, [REDSHIFT_E2E_SCRIPT, "down"], { stdio: "pipe" });
    } catch {
      // best-effort — the state file itself records what (if anything) needs deleting
    }
    return undefined;
  }
  const stdout = execFileSync(PYTHON, [REDSHIFT_E2E_SCRIPT, "up"], {
    stdio: ["ignore", "pipe", "inherit"],
    maxBuffer: 16 * 1024 * 1024,
    timeout: 15 * 60 * 1000,
  }).toString("utf8");
  return JSON.parse(stdout.trim().split("\n").pop()!) as RedshiftConnection;
}

export interface SynapseConnection {
  /** What `down` deletes inside the existing resource group; null for a pinned workspace. */
  lane: { resource_group: string; workspace: string; storage: string } | null;
  sql_server: string;
  database: string;
  adls_url: string;
}

/** Provisions (or tears down) the ephemeral Azure Synapse lane via `scripts/synapse_e2e.py` — see
 * that script's own module doc. `up`'s stdout is the connection JSON; `down` is always safe to
 * call (a no-op if `up` never ran or already tore down). */
export function provisionSynapse(cmd: "up" | "down"): SynapseConnection | undefined {
  if (cmd === "down") {
    try {
      execFileSync(PYTHON, [SYNAPSE_E2E_SCRIPT, "down"], { stdio: "pipe" });
    } catch {
      // best-effort — the state file itself records what (if anything) needs deleting
    }
    return undefined;
  }
  const stdout = execFileSync(PYTHON, [SYNAPSE_E2E_SCRIPT, "up"], {
    stdio: ["ignore", "pipe", "inherit"],
    maxBuffer: 16 * 1024 * 1024,
    timeout: 30 * 60 * 1000,
  }).toString("utf8");
  return JSON.parse(stdout.trim().split("\n").pop()!) as SynapseConnection;
}
