#!/bin/bash
# The timed run's job on the Spot VM (timing.sh sends it; spot-bench.sh runs it with REF set).
#   setup:  clone the public repo at REF, Rust, uv sync, the DuckDB extensions; the host's facts
#   and for each stage in STAGES:
#   smoke-STAGE: the whole path at its smallest
#   lean, observed: the published run in that configuration, every size, every concurrency step
#   features: what each feature alone, and governance, add to a request
#   roles: both roles at every size; pgjson: PostgreSQL's JSON against the encoder's;
#   scaling: 1 to 8 product cores
#   nested: the nested reads against Hasura; nested-detail: over the tables of that stage, the
#   slower cases taken apart, 1 to 8 CPUs, the check and the report
set -uo pipefail
source ~/step.sh
SRC=~/src

setup() {
  set -e
  git clone -q https://github.com/simpleishard-llc/provisa.git "$SRC"
  curl -fsSL https://sh.rustup.rs | sh -s -- -y -q --profile minimal
  . "$HOME/.cargo/env"
  cd "$SRC" && git checkout -q "$REF" && git rev-parse HEAD > ~/out/setup.sha
  if [ -n "$PRODUCT_REF" ]; then
    git checkout -q "$PRODUCT_REF" -- provisa rust pyproject.toml uv.lock
    git rev-parse "$PRODUCT_REF" > ~/out/product.sha
  fi
  uv sync --frozen --extra dev -q
  .venv/bin/python scripts/stage_duckdb_extensions.py
  mkdir -p ~/out/setup
  { nproc; free -b; uname -r; cat /sys/fs/cgroup/cgroup.subtree_control; df -B1 /;
    grep -H . /sys/devices/system/cpu/cpu*/topology/thread_siblings_list; } > ~/out/setup/host.txt
}

profilers() {
  # perf and py-spy, for the breakdown of the slower cases
  set -e
  sudo apt-get install -y -qq "linux-tools-$(uname -r)" > /dev/null
  sudo sysctl -w kernel.perf_event_paranoid=-1 kernel.kptr_restrict=0
  uv tool install -q py-spy
  perf --version
  "$HOME/.local/bin/py-spy" --version
}

nested() {
  # nested SCRIPT ARGS: a command over the nested run's results, its output kept beside them
  cd "$SRC"
  local script=$1; shift
  PYTHONPATH=.:demo/named/perf/bench .venv/bin/python "demo/named/perf/bench/$script" "$@"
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

# The cores of the nested run's scaling table: 8 CPUs for the product under test.
WIDE="--postgresql-cores 7 --product-cores 4 --harness-cores 4"

smoke_scaling() {
  # shellcheck disable=SC2086
  step smoke-nested-scaling bench nested_bench.py smoke-nested-scaling --parts scaling $WIDE \
    --cpus 1 2 --clients 1 --warm-s 1 --window-s 1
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
  nested)
    export PATH="$HOME/.local/bin:$PATH"
    step profilers profilers
    SMOKE=restricted
    for part in flags statements; do
      case " $PARTS " in *" $part "*) SMOKE="$SMOKE $part";; esac
    done
    # shellcheck disable=SC2086
    step smoke-nested bench nested_bench.py smoke-nested --parts $SMOKE paths --largest 100 \
      --clients 1 16 --warm-s 1 --window-s 1 --mix-warm-s 5 --trace-s 2
    case " $STAGES " in *" nested-detail "*) smoke_scaling;; esac
    # A step each: what is finished is fetched, whatever becomes of the VM.
    for part in $PARTS; do
      step "nested-$part" bench nested_bench.py "nested-$part" --parts "$part" \
        --window-s 4
    done;;
  nested-scaling)
    smoke_scaling
    # shellcheck disable=SC2086
    step nested-scaling bench nested_bench.py nested-scaling --parts scaling $WIDE;;
  nested-detail)
    export PATH="$HOME/.local/bin:$PATH"
    step profilers profilers
    mkdir -p ~/out/nested
    if [ -f ~/nested-tables.tgz ]; then
      tar -xzf ~/nested-tables.tgz -C ~/out/nested  # the tables of the stage "nested"
      CARRIED=carried
      EARLIER="--earlier $SRC/demo/named/perf/bench/results/competitor-timing/2026-12-13/lean"
    else  # that stage ran on this VM; the table of a part that failed holds only some of its rows
      CARRIED="" EARLIER=""
      for part in $PARTS; do
        ! grep -q "^nested-$part rc=0 " ~/out/rc ||
          cp ~/out/nested-"$part"/nested-"$part".json ~/out/nested/
      done
    fi
    for part in $PARTS; do  # a table the run before did not finish
      [ -f ~/out/nested/nested-"$part".json ] ||
        step "nested-$part" bench nested_bench.py nested --parts "$part" --window-s 4
    done
    # shellcheck disable=SC2086
    step nested bench nested_bench.py nested $EARLIER --parts $CARRIED paths
    # shellcheck disable=SC2086
    step nested-slower nested nested_slower.py ~/out/nested $EARLIER
    # shellcheck disable=SC2086
    step nested-scaling bench nested_bench.py nested-scaling --parts scaling $WIDE
    # shellcheck disable=SC2086
    step nested-report nested nested_report.py ~/out/nested $EARLIER \
      --scaling ~/out/nested-scaling;;
  *)
    step "smoke-$stage" bench competitor_timing.py "smoke-$stage" --configuration "$stage" \
      --sizes 1 10 --concurrency 1 4 --restarts 1 --warmup-s 0.5 --window-s 1 --compile-shapes 20
    step "$stage" bench competitor_timing.py "$stage" --configuration "$stage";;
  esac
done
finish
