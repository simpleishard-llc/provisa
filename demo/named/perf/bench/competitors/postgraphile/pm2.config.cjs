// Copyright (c) 2026 Kenneth Stott
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.
//
// PostGraphile under PM2 in cluster mode (REQ-2396, amended 2026-12-15 81c82cd1a7), read by pm2-runtime
// (start.sh). The instances are BENCH_INSTANCES, which start.sh sets to the logical CPUs of the
// container's cpuset: PM2 takes the count of a file's app from the file, not from -i. Each instance
// is started once: one that exits is not started again behind the bench's back. Its CLI with the bench's config.
// BENCH_NODE_ARGS is what start.sh gives node (OpenTelemetry's --import when BENCH_OTEL is on).
const instances = Number(process.env.BENCH_INSTANCES);
if (!Number.isInteger(instances) || instances < 1) {
  throw new Error(`BENCH_INSTANCES is "${process.env.BENCH_INSTANCES}": expected the CPUs of the cpuset`);
}
const nodeArgs = process.env.BENCH_NODE_ARGS ?? "";

module.exports = {
  apps: [
    {
      name: "postgraphile",
      script: "node_modules/.bin/postgraphile",
      args: ["-C", "graphile.config.mjs"],
      exec_mode: "cluster",
      instances,
      autorestart: false,
      node_args: nodeArgs ? nodeArgs.split(" ") : [],
    },
  ],
};
