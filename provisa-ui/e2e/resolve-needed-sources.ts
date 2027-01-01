// Copyright (c) 2026 Kenneth Stott
// Canary: b40658f1-dcdd-40ff-996d-2cbe01238a81
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// What global-setup.ts starts for THIS invocation and holds up for its whole length: the demo
// sources (demo-source-containers.ts) of the spec files that do not start their own. The files are
// read from the Playwright invocation's own positional arguments, so nothing needs to be remembered
// or declared per-run.
//
// source-to-query.spec.ts is not one of them: it starts each demo source for the cases that read it
// and removes it after them. Started here instead, all eight were up for the whole of a run that
// named the file, its mysql and trino cases included: 14.0 of 15.7 GB used (run 52310367840).
// Neither are the engine-swap specs (REQ-1730): each case starts and removes its own container.

import * as path from "path";

import { DEMO_SOURCES, type DemoSource } from "./demo-source-containers";

// Files that read one or more DEMO_SOURCES containers and leave starting them to global setup.
const FIXED_FILE_NEEDS: Record<string, readonly DemoSource[]> = {
  "hasura-import.spec.ts": ["chinook"],
};

// A spec argument may carry a line (and column) filter -- `e2e/x.spec.ts:144` -- which the CI's
// targeted reruns always pass. Matching only a bare `.spec.ts` suffix dropped those arguments, so a
// targeted run of one test never started the container its file reads (run 40693926851: "No such
// container").
const SPEC_ARG = /^(.+\.spec\.ts)(?::\d+){0,2}$/;

function argSpecFiles(): string[] {
  return process.argv.flatMap((a) => {
    const m = SPEC_ARG.exec(a);
    return m ? [path.basename(m[1])] : [];
  });
}

export interface NeededSources {
  /** The exact demo-source-containers.ts subset this invocation needs. */
  sources: DemoSource[];
}

/** The projects named on the command line (`--project core`, `--project=core`). */
function argProjects(): string[] {
  const argv = process.argv;
  const found: string[] = [];
  for (let i = 0; i < argv.length; i++) {
    if (argv[i] === "--project" && argv[i + 1]) found.push(argv[i + 1]);
    else if (argv[i].startsWith("--project=")) found.push(argv[i].slice("--project=".length));
  }
  return found;
}

function needsOf(files: readonly string[]): NeededSources {
  const needed = new Set(files.flatMap((f) => FIXED_FILE_NEEDS[f] ?? []));
  return { sources: DEMO_SOURCES.filter((s) => needed.has(s)) };
}

export function resolveNeededSources(): NeededSources {
  const files = argSpecFiles();
  if (files.length > 0) return needsOf(files);
  // A run of the "core-provisioning" project alone holds none up: each of its specs starts its own
  // sources, and none runs beside another's (run 40120866556: Exasol beside Elasticsearch, Cassandra
  // and Splunk ran the 16 GB runner out of memory).
  const projects = argProjects();
  if (projects.length === 1 && projects[0] === "core-provisioning") return { sources: [] };
  // Any other run without a file argument may reach every file.
  return needsOf(Object.keys(FIXED_FILE_NEEDS));
}
