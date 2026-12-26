// Copyright (c) 2026 Kenneth Stott
// Canary: c05bce3f-6a7b-4cfc-9e33-92e11c60f3c7
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// The renderer of render_graph and of an agent's chart image, one process per call: a DrawRequest,
// or a ChartRequest under `chart`, as JSON on stdin, the PNG on stdout. A failure writes its reason to stderr and exits non-zero.

import type { ChartRequest } from "./chart";
import type { DrawRequest } from "./draw";

async function readStdin(): Promise<string> {
  const chunks: Buffer[] = [];
  for await (const chunk of process.stdin) chunks.push(chunk as Buffer);
  return Buffer.concat(chunks).toString("utf8");
}

try {
  const req = JSON.parse(await readStdin()) as DrawRequest | { chart: ChartRequest };
  // Loaded for the drawing asked for: a chart needs none of what a graph is drawn with.
  const png =
    "chart" in req
      ? (await import("./chart")).drawChart(req.chart)
      : await (await import("./draw")).drawPng(req);
  process.stdout.write(png);
} catch (e) {
  process.stderr.write(`${e instanceof Error ? e.message : String(e)}\n`);
  process.exitCode = 1;
}
