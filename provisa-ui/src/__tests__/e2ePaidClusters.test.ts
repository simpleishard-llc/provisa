// Copyright (c) 2026 Kenneth Stott
// Canary: b2835293-4c5f-404a-ad35-edf403a1f6d5
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-254: a Redshift cluster or Synapse workspace the swap specs made and could not delete bills
// until someone deletes it, so a `down` that fails fails the run and names what is left standing.
// The two CLI bridges (scripts/redshift_e2e.py, scripts/synapse_e2e.py) are stood in for by a
// script of this test's own: no cloud is reached.

import { execFileSync } from "node:child_process";
import { mkdtempSync, rmSync, writeFileSync } from "node:fs";
import os from "node:os";
import path from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Run } from "../../e2e/paid-clusters";

// Handed to every call below: the real scripts make paid clusters wherever credentials are held.
const stub = { script: "", ran: [] as string[][] };
const run: Run = (_python, args, options) => {
  stub.ran.push(args);
  return execFileSync(process.execPath, ["-e", stub.script], options);
};

const CASES = [
  {
    name: "Redshift",
    script: "redshift_e2e.py",
    stateVar: "REDSHIFT_E2E_STATE_FILE",
    state: {
      workgroup: "provisa-e2e-wg-20261214",
      namespace: "provisa-e2e-20261214",
      password: "not-to-be-shown",
    },
    standing: ["workgroup provisa-e2e-wg-20261214", "namespace provisa-e2e-20261214"],
  },
  {
    name: "Synapse",
    script: "synapse_e2e.py",
    stateVar: "SYNAPSE_E2E_STATE_FILE",
    state: {
      lane: { resource_group: "rg-ci", workspace: "provisa-syn-e2e-1", storage: "provisasyn1" },
    },
    standing: ["workspace provisa-syn-e2e-1", "storage account provisasyn1", "rg-ci"],
  },
] as const;

describe.each(CASES)("the $name bridge", ({ name, script, stateVar, state, standing }) => {
  let dir: string;
  let stateFile: string;
  let provision: (cmd: "up" | "down") => unknown;

  beforeEach(async () => {
    dir = mkdtempSync(path.join(os.tmpdir(), "paid-cluster-"));
    stateFile = path.join(dir, "state.json");
    vi.stubEnv(stateVar, stateFile);
    stub.ran.length = 0;
    vi.resetModules();
    const module = await import("../../e2e/paid-clusters");
    const real = name === "Redshift" ? module.provisionRedshift : module.provisionSynapse;
    provision = (cmd) => real(cmd, run);
  });

  afterEach(() => {
    vi.unstubAllEnvs();
    rmSync(dir, { recursive: true });
  });

  function failure(): string {
    try {
      provision("down");
    } catch (e) {
      return (e as Error).message;
    }
    throw new Error("down passed");
  }

  it("fails a down that fails, with what it said and what is left standing", () => {
    writeFileSync(stateFile, JSON.stringify(state));
    stub.script =
      "console.log('asked for the delete'); console.error('AccessDenied: no'); process.exit(1)";
    const message = failure();
    for (const left of standing) expect(message).toContain(left);
    expect(message).toContain("asked for the delete");
    expect(message).toContain("AccessDenied: no");
    expect(message).toContain(`${script} down`);
    expect(message).not.toContain("not-to-be-shown");
  });

  it("fails a down that fails with no state file, naming the file", () => {
    stub.script = "console.error('ModuleNotFoundError'); process.exit(1)";
    const message = failure();
    expect(message).toContain("ModuleNotFoundError");
    expect(message).toContain(stateFile);
  });

  it("passes a down that deletes everything, or finds nothing", () => {
    stub.script = "process.exit(0)";
    expect(provision("down")).toBeUndefined();
    expect(stub.ran.map((args) => [path.basename(args[0]), args[1]])).toEqual([[script, "down"]]);
  });

  it("gives up and down the same state file, and returns the connection up prints", () => {
    stub.script = `console.log('progress'); console.log(JSON.stringify({ at: process.env.${stateVar} }))`;
    expect(provision("up")).toEqual({ at: stateFile });
  });
});
