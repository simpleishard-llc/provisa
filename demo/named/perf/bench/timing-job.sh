#!/bin/bash
# The timed run's job on the Spot VM (timing.sh sends it; spot-bench.sh runs it with REF set).
#   setup:  clone the public repo at REF, Rust, uv sync, the DuckDB extensions; the host's facts
#   and for each stage in STAGES:
#   smoke-STAGE: the whole path at its smallest
#   lean, observed: the published run in that configuration, every size, every concurrency step
#   features: what each feature alone, and governance, add to a request
#   roles: both roles at every size; pgjson: PostgreSQL's JSON against the encoder's;
#   scaling: 1 to 8 product cores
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
  case $stage in
  features)
    step smoke-features bench feature_cost.py smoke-features --mix-buckets 1 1000 --mix-requests 40
    step features bench feature_cost.py features;;
  roles)
    step smoke-roles bench role_table.py smoke-roles --sizes 1 1000 --concurrency 1 4 --window-s 1
    step roles bench role_table.py roles;;
  pgjson)
    step smoke-pgjson bench pg_json_forms.py smoke-pgjson --sizes 1 1000 --rounds 1 \
      --warmup-s 0.1 --window-s 0.2
    step pgjson bench pg_json_forms.py pgjson;;
  scaling)
    SPLIT="--postgresql-cores 5 --product-cores 8 --harness-cores 2"
    # shellcheck disable=SC2086
    step smoke-scaling bench scaling_table.py smoke-scaling $SPLIT --cores 1 --clients 1 16 \
      --sizes 1 --window-s 1
    # shellcheck disable=SC2086
    step scaling bench scaling_table.py scaling $SPLIT;;
  *)
    step "smoke-$stage" bench competitor_timing.py "smoke-$stage" --configuration "$stage" \
      --sizes 1 10 --concurrency 1 4 --restarts 1 --warmup-s 0.5 --window-s 1 --compile-shapes 20
    step "$stage" bench competitor_timing.py "$stage" --configuration "$stage";;
  esac
done
finish
