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
#   raw: Provisa against the statement it sent, run straight against PostgreSQL by pgbench
#   engines: TPC-H at SCALE through Provisa on PostgreSQL as the engine and on Trino
#   mixed: a 1-row read quiet and beside a TPC-H join load at SCALE, through each product
#   raw-sources: the same on MySQL, SQL Server and Oracle as direct sources and on PostgreSQL as
#   the engine, a step a target (Microsoft's ODBC driver installed first, for SQL Server)
#   no-index: the nested forms of the lean timing on the database without the child keys' indexes
#   cores: every product proven to use every CPU of its cpuset (cores.py), in the flat timing's
#   smoke and in the nested forms two_lists and parents_children at 16 clients
#   nested-index: the nested rounds with the child keys' indexes; nested-no-index: the rounds
#   without them, on a VM of their own
#   nested-few-rows: zone_trips and two_lists at LIMIT 10 and 50 in the rounds of ROUNDS, for zones
#   drawn by their trips and for zones with fewer trips than the limit, a step each in turn; then
#   the first requests after a restart
#   nested-smoke: the smoke of nested-index (every form up to 100 rows, with the child keys' indexes
#   and without), and the restricted role's table, against every product named that plays it
#   nested-index-more: the rounds of 2026-12-14 that did not fit its VM, on its bench
#   nested-index-cpus: the third round of its table by CPUs alone
#   lean-rounds: the lean timing and the mix with drawn values, uncached, in the rounds of ROUNDS,
#   each a step; no-index-rounds: the same on the database without the child keys' indexes
set -uo pipefail
source ~/step.sh
SRC=~/src

product_of() {
  # product_of SHA: the product of SHA in the clone of REF, and nothing of REF's own. A file REF
  # adds under provisa/ or rust/ is removed: checked out over it, SHA's files would sit beside
  # it, and a module that imports one of SHA's under a name it no longer has fails at import
  # (bigquery_lists.quantified, 2026-12-21).
  git rm -rq --ignore-unmatch provisa rust
  git checkout -q "$1" -- provisa rust pyproject.toml uv.lock
  git rev-parse "$1" > ~/out/product.sha
}

setup() {
  set -e
  git clone -q https://github.com/simpleishard-llc/provisa.git "$SRC"
  curl -fsSL https://sh.rustup.rs | sh -s -- -y -q --profile minimal
  . "$HOME/.cargo/env"
  cd "$SRC" && git checkout -q "$REF" && git rev-parse HEAD > ~/out/setup.sha
  if [ -n "$PRODUCT_REF" ]; then product_of "$PRODUCT_REF"; fi
  uv sync --frozen --extra dev -q
  .venv/bin/python scripts/stage_duckdb_extensions.py
  mkdir -p ~/out/setup
  { nproc; free -b; uname -r; cat /sys/fs/cgroup/cgroup.subtree_control; df -B1 /;
    grep -H . /sys/devices/system/cpu/cpu*/topology/thread_siblings_list; } > ~/out/setup/host.txt
}

odbc() {
  # Microsoft's ODBC Driver 18, which pyodbc reads SQL Server with: Provisa's driver and the raw
  # side's client alike
  set -e
  curl -fsSL https://packages.microsoft.com/keys/microsoft.asc |
    sudo gpg --batch --yes --dearmor -o /usr/share/keyrings/microsoft-prod.gpg
  curl -fsSL "https://packages.microsoft.com/config/ubuntu/$(lsb_release -rs)/prod.list" |
    sudo tee /etc/apt/sources.list.d/mssql-release.list > /dev/null
  sudo apt-get update -qq
  sudo ACCEPT_EULA=Y DEBIAN_FRONTEND=noninteractive apt-get install -y -qq msodbcsql18 unixodbc \
    > /dev/null
  odbcinst -q -d -n "ODBC Driver 18 for SQL Server"
}

# The targets of the stage raw-sources (raw_sources.TARGETS), the published ones first, unless
# timing.sh --targets named some.
RAW_TARGETS=${RAW_TARGETS:-mysql pg-engine sqlserver oracle}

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
  # Provisa's server log, copied beside the step's results when each server stops
  # (isolated_server._keep_log)
  local logs=~/out/"$name"/provisa-log rc=0
  # shellcheck disable=SC2086
  PROVISA_TEST_SERVER_LOG_DIR=$logs \
  PYTHONPATH=.:demo/named/perf/bench .venv/bin/python "demo/named/perf/bench/$script" run \
    --out ~/out/"$name" --mem-limit "$MEM_LIMIT" --months $MONTHS $PRODUCTS "$@" || rc=$?
  # sync.sh fetches no *.stderr: each kept log is renamed .log before the step's rc line
  for f in "$logs"/*.stderr; do [ -f "$f" ] && mv "$f" "${f%.stderr}.log"; done
  return "$rc"
}

engine() {
  # engine NAME ARGS: engine_bench.py, its results in ~/out/NAME
  cd "$SRC"
  local name=$1; shift
  PYTHONPATH=.:demo/named/perf/bench .venv/bin/python demo/named/perf/bench/engine_bench.py run \
    --out ~/out/"$name" "$@"
}

mixed() {
  # mixed NAME ARGS: mixed_analytic.py, its results in ~/out/NAME
  cd "$SRC"
  local name=$1; shift
  PYTHONPATH=.:demo/named/perf/bench .venv/bin/python demo/named/perf/bench/mixed_analytic.py run \
    --out ~/out/"$name" "$@"
}

# The cores of the nested run's scaling table: 8 CPUs for the product under test.
WIDE="--postgresql-cores 7 --product-cores 4 --harness-cores 4"

smoke_scaling() {
  # shellcheck disable=SC2086
  step smoke-nested-scaling bench nested_bench.py smoke-nested-scaling --parts scaling $WIDE \
    --cpus 1 2 --clients 1 --warm-s 1 --window-s 1
}

# Of the stage nested-index: how long one request may take, each round's windows, and what a
# database without the child keys' indexes is played with.
LIMITED="--limit-s 30 --window-s 2.5 --warm-s 1.5 --mix-warm-s 5"
NO_INDEX="--no-child-index --mix-window-s 35"
# The windows of the rounds 2 and 3 of 2026-12-14, after LIMITED's, so they win
ROUND="--window-s 1.5 --warm-s 1"

indexed() {
  # indexed NAME ARGS: one step on the database with the indexes
  local name=$1; shift
  # shellcheck disable=SC2086
  step "$name" bench nested_bench.py "$name" $LIMITED "$@"
}

no_index() {
  # shellcheck disable=SC2086
  indexed "$@" $NO_INDEX
}

scaled() {
  # shellcheck disable=SC2086
  indexed "$1" --parts scaling $WIDE
}

# Of the smoke of nested-index: each step at its smallest.
INDEX_SMOKE="--clients 1 16 --warm-s 1 --window-s 1 --mix-warm-s 2 --gate-draws 1"

round() {
  # round indexed|no_index N: round N of the lean part; the first also reads every plan and the
  # SQL of the role that may only read
  local how=$1 n=$2
  if [ "$how" = indexed ]; then
    if [ "$n" = 1 ]; then indexed indexed-1 --parts lean plans reader
    else indexed "indexed-$n" --parts lean --gate-draws 1; fi
  else
    if [ "$n" = 1 ]; then no_index no-index-1 --parts lean plans reader --gate-draws 2
    else no_index "no-index-$n" --parts lean --gate-draws 1; fi
  fi
}

smoke_with() {
  # shellcheck disable=SC2086
  indexed smoke-index --parts lean wide plans reader aggregate pools --largest 100 $INDEX_SMOKE \
    --pools 5 10 --pool-rounds 1
}

smoke_without() {
  # shellcheck disable=SC2086
  no_index smoke-no-index --parts lean plans reader --largest 100 $INDEX_SMOKE
}

# Of the stage nested-few-rows: the forms, their limits, and as many answers compared whole before
# the timing as reach most of the zones with few rows.
FEW_ROWS="--forms zone_trips two_lists --limits 10 50"
FEW_GATE="--gate-draws 48"

drawn() {
  # drawn busy|few NAME ARGS: one step of that draw
  local draw=$1 name=$2; shift 2
  [ "$draw" = busy ] || set -- "$@" --sparse-zone
  # shellcheck disable=SC2086
  indexed "$name" $FEW_ROWS "$@"
}

few_rows() {
  # shellcheck disable=SC2086
  for draw in busy few; do
    drawn "$draw" "smoke-$draw" --parts lean plans compile $INDEX_SMOKE --restarts 1
  done
  # Each step loads PostgreSQL and starts both products anew, so no draw is played on plans the
  # other left; which draw is first alternates.
  for n in $ROUNDS; do
    local order="busy few"
    [ $((n % 2)) = 1 ] || order="few busy"
    # shellcheck disable=SC2086
    for draw in $order; do drawn "$draw" "$draw-$n" --parts lean plans $FEW_GATE; done
  done
  for draw in busy few; do drawn "$draw" "$draw-first" --parts compile --restarts 5; done
}

index_smoke() {
  smoke_with
  smoke_without
}

# Of the stages lean-rounds and no-index-rounds (REQ-2396, amended 2026-12-15: a margin of error
# from at least 3 rounds on one VM): the lean timing, uncached, no cold start and no first-compile
# stream, the mix with its variables drawn per request, on a load generator of 10 cores and Redis
# and the OTLP receiver on a core of their own (an n2-standard-32: 1 + 2 + 2 + 1 + 10 cores).
ROUND_ARGS="--configuration lean --restarts 0 --modes uncached --compile-shapes 0"
ROUND_SPLIT="--harness-cores 10 --service-cores 1"

rounds() {
  # rounds NAME ARGS: the smoke, then each round of ROUNDS as a step of its own, so a round that
  # is finished is fetched whatever becomes of the VM; timing_rounds.py makes their tables
  local name=$1; shift
  # shellcheck disable=SC2086
  step "smoke-$name-rounds" bench competitor_timing.py "smoke-$name-rounds" $ROUND_ARGS "$@" \
    $ROUND_SPLIT --sizes 1 10 --concurrency 1 4 --warmup-s 0.5 --window-s 1 --mix-requests 20 \
    --mix-buckets 1 10 100 $TIMING_ARGS
  for n in $ROUNDS; do
    # shellcheck disable=SC2086
    step "$name-$n" bench competitor_timing.py "$name-$n" $ROUND_ARGS "$@" $ROUND_SPLIT $TIMING_ARGS
  done
}

compared() {
  # The products the nested comparison names, of PRODUCTS: Provisa is the one compared, and
  # Constellation plays the flat timing alone (nested_forms.COMPETITORS)
  printf '%s' "$PRODUCTS" | sed -e 's/--product provisa//' -e 's/--product constellation//'
}

up_for() {
  # up_for MINUTES: whether the VM has been up for less (nested-index-more)
  [ "$(cut -d. -f1 /proc/uptime)" -lt $(($1 * 60)) ]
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
      # shellcheck disable=SC2086
      step "nested-$part" bench nested_bench.py "nested-$part" --parts "$part" \
        --window-s 4 ${NESTED_ARGS:-}
    done;;
  nested-index)
    # Three rounds with the child keys' indexes, or those of ROUNDS. A VM lives four hours at most,
    # so the many parents and the table by CPUs are nested-index-wide, and the rounds
    # without the indexes nested-no-index (nested-bench-rerun, lead decision 2026-12-15).
    for n in $ROUNDS; do round indexed "$n"; done;;
  nested-index-wide)
    indexed indexed-wide --parts wide plans aggregate pools
    for n in 1 2 3; do scaled "scaling-$n"; done;;
  nested-no-index)
    for n in $ROUNDS; do round no_index "$n"; done;;
  nested-few-rows)
    few_rows;;
  nested-no-index-wide)
    no_index no-index-wide --parts wide plans;;
  nested-index-more)
    # The rounds of 2026-12-14 that did not fit its VM, played by its bench (366348cffa), which
    # takes no --product, with the windows its rounds 2 and 3 had.
    PRODUCTS=""
    smoke_scaling
    # shellcheck disable=SC2086
    indexed scaling-2 --parts scaling $WIDE $ROUND
    # shellcheck disable=SC2086
    no_index no-index-2 --parts lean --gate-draws 1 $ROUND
    # shellcheck disable=SC2086
    indexed scaling-3 --parts scaling $WIDE $ROUND
    # The VM ends at 230 minutes; a round without the indexes takes about 45.
    # shellcheck disable=SC2086
    if up_for 180; then no_index no-index-3 --parts lean --gate-draws 1 $ROUND; fi;;
  nested-index-cpus)
    # The third round of the table by CPUs of nested-index-more, whole, on a VM of its own: in the
    # bench of 366348cffa a server's workers may fork before it joins its cgroup (96c44407b3), and
    # the round stops.
    PRODUCTS=""
    # shellcheck disable=SC2086
    indexed scaling-3 --parts scaling $WIDE $ROUND;;
  engines)
    step smoke-engines engine smoke-engines --scale 0.1 --rounds 1 --clients 1 2 --timeout-s 60
    # The VM ends at HOURS less 10 minutes (spot-bench.sh's guest shutdown): the timed rounds stop
    # starting 30 minutes before that (200 minutes of uptime at 4 h). Read after the smoke, which
    # the budget's clock (the run's own start) does not see.
    BUDGET=$(( (HOURS * 60 - 40) * 60 - $(cut -d. -f1 /proc/uptime) ))
    # the step is named as its results directory: the sync fetches out/STEP. Each timed step
    # writes a step of its own to the rc file as it ends (engine_bench.checkpoint), fetched at once.
    step "engines-sf$SCALE" engine "engines-sf$SCALE" --scale "$SCALE" --budget-s "$BUDGET" \
      --checkpoint-rc ~/out/rc;;
  mixed)
    step smoke-mixed mixed smoke-mixed --scale 0.1 --rounds 1 --clients 1 4 --warm-s 1 \
      --window-s 2 --load-warm-s 5 --load-window-s 5
    # the step is named as its results directory: the sync fetches out/STEP
    step "mixed-sf$SCALE" mixed "mixed-sf$SCALE" --scale "$SCALE";;
  cores)
    step cores-timing bench competitor_timing.py cores-timing --configuration lean \
      --sizes 1 10 --concurrency 1 4 --restarts 1 --warmup-s 0.5 --window-s 1 --compile-shapes 20
    # shellcheck disable=SC2086
    PRODUCTS=$(compared) indexed cores-nested --parts lean wide --forms two_lists --largest 100 \
      --clients 16 --gate-draws 1;;
  nested-smoke)
    PRODUCTS=$(compared)
    index_smoke
    # the restricted role on every product named: with PostGraphile the masked column is left out
    # shellcheck disable=SC2086
    indexed smoke-restricted --parts restricted --largest 100 $INDEX_SMOKE;;
  raw)
    step smoke-raw bench raw_bench.py smoke-raw --sizes 1 100 --clients 1 64 --rounds 1 \
      --warmup-s 0.5 --window-s 1
    step raw bench raw_bench.py raw;;
  raw-sources)
    step odbc odbc
    # shellcheck disable=SC2046
    step smoke-raw-sources bench raw_sources.py smoke-raw-sources \
      $(for t in $RAW_TARGETS; do printf -- '--target %s ' "$t"; done) \
      --sizes 1 100 --clients 1 64 --rounds 1 --warmup-s 0.5 --window-s 1
    # A step each: what is finished is fetched, whatever becomes of the VM.
    for target in $RAW_TARGETS; do
      step "raw-$target" bench raw_sources.py "raw-$target" --target "$target"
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
  lean-rounds)
    rounds lean;;
  no-index-rounds)
    rounds no-index --no-child-index;;
  no-index)
    NESTED_ALONE="--configuration lean --no-child-index --families zone_trips --no-mix"
    # shellcheck disable=SC2086
    step smoke-no-index bench competitor_timing.py smoke-no-index $NESTED_ALONE --sizes 1 10 \
      --concurrency 1 4 --warmup-s 0.5 --window-s 1 --compile-shapes 0 $TIMING_ARGS
    # shellcheck disable=SC2086
    step no-index bench competitor_timing.py no-index $NESTED_ALONE --compile-shapes 0 $TIMING_ARGS;;
  *)
    # shellcheck disable=SC2086
    step "smoke-$stage" bench competitor_timing.py "smoke-$stage" --configuration "$stage" \
      --sizes 1 10 --concurrency 1 4 --restarts 1 --warmup-s 0.5 --window-s 1 --compile-shapes 20 \
      $TIMING_ARGS
    # shellcheck disable=SC2086
    step "$stage" bench competitor_timing.py "$stage" --configuration "$stage" $TIMING_ARGS;;
  esac
done
finish
