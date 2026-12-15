// Copyright (c) 2026 Kenneth Stott
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.
//
// One Node process a logical CPU the container is given (REQ-2396, amended 2026-12-15: every
// product uses every core it is given), by Node's cluster module, which is how Node's own
// documentation runs a server on more than one core: the workers share one listening port, the
// primary hands each new connection to one of them. os.availableParallelism() is the CPUs of the
// process's affinity mask, which is the container's cpuset.
//
//   node cluster.mjs [NODE OPTION ...] -- SCRIPT [ARG ...]
//
// Each worker runs SCRIPT with ARGs under the Node options given before "--" (start.sh passes
// `--import ./otel.mjs` there when BENCH_OTEL is on). A worker that exits takes the container down
// with it: nothing is restarted behind the bench's back. The same file is in competitors/apollo and
// competitors/postgraphile (each image is built from its own directory).
import cluster from "node:cluster";
import { availableParallelism } from "node:os";

const argv = process.argv.slice(2);
const split = argv.indexOf("--");
if (split < 0 || split === argv.length - 1) {
  console.error("usage: node cluster.mjs [NODE OPTION ...] -- SCRIPT [ARG ...]");
  process.exit(2);
}
const execArgv = argv.slice(0, split);
const [exec, ...args] = argv.slice(split + 1);
const workers = availableParallelism();

cluster.setupPrimary({ exec, args, execArgv });
console.log(`cluster: ${workers} workers of ${exec}, one a CPU (os.availableParallelism())`);
for (let i = 0; i < workers; i += 1) {
  cluster.fork();
}

let stopping = false;
cluster.on("exit", (worker, code, signal) => {
  if (stopping) {
    if (Object.keys(cluster.workers).length === 0) process.exit(0);
    return;
  }
  console.error(`cluster: worker ${worker.process.pid} exited (code ${code}, signal ${signal})`);
  stopping = true;
  for (const other of Object.values(cluster.workers)) other.process.kill("SIGTERM");
  process.exit(1);
});

// As the container's first process this one gets docker's SIGTERM: it passes it to every worker
// and ends when they have.
for (const sig of ["SIGTERM", "SIGINT"]) {
  process.on(sig, () => {
    stopping = true;
    for (const worker of Object.values(cluster.workers)) worker.process.kill(sig);
    if (Object.keys(cluster.workers).length === 0) process.exit(0);
  });
}
