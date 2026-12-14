// Copyright (c) 2026 Kenneth Stott
// Canary: b90875e6-a4d9-4600-b36f-b814e2a2ad26
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// The paid clusters the engine-swap specs make for themselves and delete after (maintainer
// 2026-11-10, "Paid cloud resources"): Redshift Serverless and Azure Synapse.

import { execFileSync, type ExecFileSyncOptions } from "node:child_process";
import fs from "node:fs";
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

// Where each bridge records what it made. The defaults are the scripts' own, so a `down` run by hand
// finds the file; both commands are given the path, so they and the message below read one file.
const REDSHIFT_STATE_FILE =
  process.env.REDSHIFT_E2E_STATE_FILE ?? "/tmp/redshift_e2e_state.json";
const SYNAPSE_STATE_FILE = process.env.SYNAPSE_E2E_STATE_FILE ?? "/tmp/synapse_e2e_state.json";

/** Runs a bridge. A unit test passes its own, so that it cannot reach the real scripts, which make
 * paid clusters on any machine that holds the credentials. */
export type Run = (file: string, args: string[], options: ExecFileSyncOptions) => string | Buffer;

/** Runs a bridge's `down` and throws when it fails (REQ-254): what it did not delete bills until
 * someone deletes it. The error names what the state file still records, which the script keeps
 * until everything is read back gone, and carries what the script said. `named` picks the names
 * out of the state: the file holds the cluster's password too. */
function tearDown<State>(
  run: Run,
  script: string,
  env: Record<string, string>,
  stateFile: string,
  named: (state: State) => string,
): void {
  try {
    run(PYTHON, [script, "down"], { stdio: "pipe", env: { ...process.env, ...env } });
  } catch (e) {
    const { stdout, stderr } = e as { stdout?: Buffer; stderr?: Buffer };
    const left = fs.existsSync(stateFile)
      ? named(JSON.parse(fs.readFileSync(stateFile, "utf8")) as State)
      : `nothing recorded: there is no ${stateFile}`;
    throw new Error(
      `${path.basename(script)} down failed: check the account, what is left may be billing.\n` +
        `Left standing: ${left}\n` +
        `${(e as Error).message}\n${stdout ?? ""}${stderr ?? ""}`,
      { cause: e },
    );
  }
}

export interface RedshiftConnection {
  host: string;
  port: number;
  database: string;
  user: string;
  password: string;
}

/** Provisions (or tears down) the ephemeral Redshift Serverless workgroup via
 * `scripts/redshift_e2e.py` — see that script's own module doc. `up`'s stdout is the connection
 * JSON; `down` is always safe to call (a no-op if `up` never ran or already tore down), and throws
 * when the cluster may still be standing. */
export function provisionRedshift(
  cmd: "up" | "down",
  run: Run = execFileSync,
): RedshiftConnection | undefined {
  if (cmd === "down") {
    tearDown(
      run,
      REDSHIFT_E2E_SCRIPT,
      { REDSHIFT_E2E_STATE_FILE: REDSHIFT_STATE_FILE },
      REDSHIFT_STATE_FILE,
      (state: { workgroup: string; namespace: string }) =>
        `workgroup ${state.workgroup}, namespace ${state.namespace}`,
    );
    return undefined;
  }
  const stdout = run(PYTHON, [REDSHIFT_E2E_SCRIPT, "up"], {
    env: { ...process.env, REDSHIFT_E2E_STATE_FILE: REDSHIFT_STATE_FILE },
    stdio: ["ignore", "pipe", "inherit"],
    maxBuffer: 16 * 1024 * 1024,
    timeout: 15 * 60 * 1000,
  }).toString("utf8");
  return JSON.parse(stdout.trim().split("\n").pop()!) as RedshiftConnection;
}

export interface SynapseConnection {
  /** What `down` deletes inside the existing resource group. */
  lane: { resource_group: string; workspace: string; storage: string };
  sql_server: string;
  database: string;
  adls_url: string;
}

/** Provisions (or tears down) the ephemeral Azure Synapse lane via `scripts/synapse_e2e.py` — see
 * that script's own module doc. `up`'s stdout is the connection JSON; `down` is always safe to
 * call (a no-op if `up` never ran or already tore down), and throws when the lane may still be
 * standing. */
export function provisionSynapse(
  cmd: "up" | "down",
  run: Run = execFileSync,
): SynapseConnection | undefined {
  if (cmd === "down") {
    tearDown(
      run,
      SYNAPSE_E2E_SCRIPT,
      { SYNAPSE_E2E_STATE_FILE: SYNAPSE_STATE_FILE },
      SYNAPSE_STATE_FILE,
      ({ lane }: Pick<SynapseConnection, "lane">) =>
        `workspace ${lane.workspace}, storage account ${lane.storage} ` +
        `(resource group ${lane.resource_group})`,
    );
    return undefined;
  }
  const stdout = run(PYTHON, [SYNAPSE_E2E_SCRIPT, "up"], {
    env: { ...process.env, SYNAPSE_E2E_STATE_FILE: SYNAPSE_STATE_FILE },
    stdio: ["ignore", "pipe", "inherit"],
    maxBuffer: 16 * 1024 * 1024,
    timeout: 30 * 60 * 1000,
  }).toString("utf8");
  return JSON.parse(stdout.trim().split("\n").pop()!) as SynapseConnection;
}
