#!/bin/bash
# The timed run's job on the Spot VM (timing.sh sends it; spot-bench.sh runs it with REF set).
#   setup:  clone the public repo at REF, Rust, uv sync, the DuckDB extensions; the host's facts
#   and for each stage in STAGES:
#   smoke-STAGE: the whole path at its smallest
#   lean, observed: the published run in that configuration, every size, every concurrency step
#   features: what each feature alone, and governance, add to a request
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

bench() {
  # bench SCRIPT NAME EXTRA_ARGS
  cd "$SRC"
  . "$HOME/.cargo/env"
  PROVISA_SOURCE_PG_PASSWORD=$(openssl rand -hex 24)
  export PROVISA_SOURCE_PG_PASSWORD
  local script=$1 name=$2; shift 2
  # shellcheck disable=SC2086
  PYTHONPATH=.:demo/named/perf/bench .venv/bin/python "demo/named/perf/bench/$script" run \
    --out ~/out/"$name" --mem-limit "$MEM_LIMIT" --months $MONTHS $PRODUCTS "$@"
}

step setup setup
for stage in $STAGES; do
  if [ "$stage" = features ]; then
    step smoke-features bench feature_cost.py smoke-features --mix-buckets 1 10 --mix-requests 40
    step features bench feature_cost.py features
  else
    step "smoke-$stage" bench competitor_timing.py "smoke-$stage" --configuration "$stage" \
      --sizes 1 10 --concurrency 1 4 --restarts 1 --warmup-s 0.5 --window-s 1 --compile-shapes 20
    step "$stage" bench competitor_timing.py "$stage" --configuration "$stage"
  fi
done
finish
