#!/bin/bash
# The timed run's job on the Spot VM (timing.sh sends it; spot-bench.sh runs it with REF set).
#   setup:  clone the public repo at REF, Rust, uv sync, the DuckDB extensions; the host's facts
#   smoke:  the whole path at sizes 1 and 10, concurrency 1 and 4, one restart, 1 s windows
#   timing: the published run, every size, every concurrency step
set -uo pipefail
source ~/step.sh
SRC=~/src

setup() {
  set -e
  git clone -q https://github.com/simpleishard-llc/provisa.git "$SRC"
  curl -fsSL https://sh.rustup.rs | sh -s -- -y -q --profile minimal
  . "$HOME/.cargo/env"
  cd "$SRC" && git checkout -q "$REF" && git rev-parse HEAD > ~/out/setup.sha
  uv sync --frozen --extra dev -q
  .venv/bin/python scripts/stage_duckdb_extensions.py
  mkdir -p ~/out/setup
  { nproc; free -b; uname -r; cat /sys/fs/cgroup/cgroup.subtree_control; df -B1 /;
    grep -H . /sys/devices/system/cpu/cpu*/topology/thread_siblings_list; } > ~/out/setup/host.txt
}

timing() {
  # timing NAME EXTRA_ARGS
  cd "$SRC"
  . "$HOME/.cargo/env"
  PROVISA_SOURCE_PG_PASSWORD=$(openssl rand -hex 24)
  export PROVISA_SOURCE_PG_PASSWORD
  local name=$1; shift
  # shellcheck disable=SC2086
  PYTHONPATH=.:demo/named/perf/bench .venv/bin/python demo/named/perf/bench/competitor_timing.py run \
    --out ~/out/"$name" --mem-limit "$MEM_LIMIT" --months $MONTHS $PRODUCTS "$@"
}

step setup setup
step smoke timing smoke --sizes 1 10 --concurrency 1 4 --restarts 1 --warmup-s 0.5 --window-s 1 --compile-shapes 20
step timing timing timing
finish
