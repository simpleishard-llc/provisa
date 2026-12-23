#!/bin/bash
# The limits probe's job on the Spot VM (limits.sh sends it; spot-bench.sh runs it with REF set).
#   setup: clone the public repo at REF, Rust, uv sync, the DuckDB extensions; the host's facts
#   smoke: one month, every product to 400,000 rows: the code path works before the long run
#   probe: the TLC months, every product past 2 GiB of answer or to its failure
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
  { nproc; free -b; uname -r; cat /sys/fs/cgroup/cgroup.subtree_control; df -B1 /; } > ~/out/setup/host.txt
}

limits() {
  # limits NAME CEILING_ARGS MONTHS...
  cd "$SRC"
  . "$HOME/.cargo/env"
  PROVISA_SOURCE_PG_PASSWORD=$(openssl rand -hex 24)
  export PROVISA_SOURCE_PG_PASSWORD
  local name=$1; shift; local ceiling=$1; shift
  PYTHONPATH=.:demo/named/perf/bench .venv/bin/python demo/named/perf/bench/competitor_limits.py run \
    --out ~/out/"$name" --mem-limit "$MEM_LIMIT" --redis-mem-limit "$REDIS_MEM_LIMIT" --months "$@" $ceiling $PRODUCTS
}

step setup setup
step smoke limits smoke "--ceiling 400000" 2024-01
# shellcheck disable=SC2086
step probe limits probe "" $MONTHS
finish
