#!/bin/bash
# The timed competitor run (REQ-2396, claim 1) on one Spot VM: competitor_timing.py brings up the
# bench PostgreSQL, the competitors and Provisa on a whole-core split (PostgreSQL, the product under
# test and the load generator on cores of their own; every product on the same cores and memory
# limit), loads the TLC months, gates on equal rows, then times every product, once in each published
# configuration (configurations.py): lean, and observed. The stage "features" is feature_cost.py on
# the same split: what each feature alone, and governance, add to a request (REQ-2403). "roles" is
# role_table.py (both roles at every size), "pgjson" pg_json_forms.py (PostgreSQL writing the JSON
# against the encoder), "scaling" scaling_table.py (1 to 8 product cores, which needs 16 physical
# ones: --machine n2-standard-32), "nested" nested_bench.py (the nested reads against Hasura alone;
# n2-standard-32 too). Every nested stage names what Provisa is compared with: --product hasura,
# --product postgraphile, or both; "nested" and "nested-detail" are of Hasura alone. One VM lives four hours at most, so each of these is a run of its own, and
# "nested" is two, one after the other: its tables, then, over them, the breakdown of every slower
# case and the scaling table ("nested-detail", which TABLES=DIR starts alone over fetched tables).
# --stages 'nested nested-detail' is both on one VM, with --parts the tables it needs ('lean
# statements' fits the four hours; all of them do not): without the cases of an earlier run.
# "nested-scaling" is its table of 1 to 8 CPUs alone. "nested-index" is the comparison in rounds on
# one VM with an index on the relationships' child keys, the first with every statement's plan;
# "nested-no-index" the same with those indexes dropped (nested_index.py). --rounds '2 3' plays
# only those rounds. "nested-index-wide" is the many parents, their plans, the pool sizes and three
# rounds of the table by CPUs, and "nested-no-index-wide" the many parents without the indexes.
# "nested-few-rows" is zone_trips and two_lists at LIMIT 10 and 50 for zones drawn by their trips
# and for zones with fewer trips than the limit, in alternating rounds on one VM (README.md).
# Each is a VM of its own: a VM lives four hours at most. "nested-index-more" is the rounds of the
# run of 2026-12-14 that did not fit its VM (two more of the table by CPUs, more without the index),
# with the windows of its rounds 2 and 3, on its bench: --ref 366348cffa --product hasura.
# "nested-index-cpus" is the third round of that table by CPUs alone.
# nested_rounds.py makes their tables. "raw" is raw_bench.py: Provisa's HTTP
# GraphQL read against the statement it sent PostgreSQL, run straight against PostgreSQL by pgbench.
# "engines" is engine_bench.py: the 22 TPC-H queries and a moderate-analytics set over two
# PostgreSQL sources read live, through Provisa on PostgreSQL as the engine and on Trino, at the
# scale factor --scale (1 or 10; one VM a scale: --machine n2-standard-32).
# "mixed" is mixed_analytic.py: a 1-row read at 1, 16 and 64 clients quiet and beside a fixed
# TPC-H join load, through Provisa direct, Provisa federated (Trino), plain Trino and PostgreSQL
# with postgres_fdw, on engine_bench.py's stack at --scale (needs --machine n2-standard-32).
# "raw-sources" is raw_sources.py, the same on MySQL, SQL Server and Oracle as direct sources and on
# PostgreSQL as the engine, one step a target (SQL Server's and Oracle's figures stay internal).
# "cores" is the smoke of every core used (REQ-2396, amended 2026-12-15; cores.py): the flat timing
# smoke over the products named, each proven in a saturating warm-up to use every CPU of its cpuset
# before it is timed, then the nested forms two_lists and parents_children at 16 clients against
# the same products. "nested-smoke" is the smoke of "nested-index" and the restricted role's table
# over the products named (Apollo Server with Prisma among them; with PostGraphile the restricted
# role's forms leave the masked column out for every product), on one VM:
#
#   demo/named/perf/bench/timing.sh --ref SHA --stages cores --product provisa --product hasura \
#     --product postgraphile --product apollo
#
#   demo/named/perf/bench/timing.sh --ref SHA [--machine n2-standard-16] [--mem-limit 16g]
#                                   [--months '2024-01'] [--product P ...]
#                                   [--stages 'lean observed' | features | roles | pgjson | scaling | nested |
#                                             nested-detail | nested-scaling | nested-index |
#                                             nested-index-wide | nested-no-index |
#                                             nested-no-index-wide | nested-few-rows |
#                                             nested-index-more |
#                                             nested-index-cpus | raw |
#                                             lean-rounds | no-index-rounds |
#                                             raw-sources | cores | nested-smoke |
#                                             engines --scale N | mixed --scale N]
#                                   [--product-ref SHA] [--parts 'restricted audited']
#                                   [--rounds '2 3'] (nested-index, nested-no-index: some rounds)
#                                   [--targets 'pg-engine oracle'] (raw-sources: some targets)
#                                   [--hours 4] (the Spot VM's run limit, spot-bench.sh --hours)
#                                   [--zones z1,z2] (the zones tried in order, spot-bench.sh --zones)
#                                   [--timing-args '--restarts 0 --modes uncached']
#                                   [--nested-args '--limit-s 30'] (each part of the stage nested)
#
# --nested-args are added to each part's step of the stage nested (after the step's own, so they
# win). With --limit-s below its default a request that fails is kept in its step and named in
# the report, instead of ending the part.
#
# --timing-args are added to every competitor_timing.py step of the stages lean, observed and
# no-index (after the step's own, so they win). "no-index" is the nested forms (zone_trips) of the
# lean timing on the same database with the indexes on the relationships' child keys dropped
# before any product starts (competitor_timing.child_indexes); lean and observed keep them, as
# Hasura's documentation advises. The rerun of 2026-12-18, uncached and with no cold start
# (REQ-2403, amended 2026-12-18), was
#
#   demo/named/perf/bench/timing.sh --ref SHA --stages 'lean no-index' \
#     --timing-args '--restarts 0 --modes uncached'
#   demo/named/perf/bench/timing.sh --ref SHA --stages observed \
#     --timing-args '--restarts 0 --modes uncached'
#
# --product-ref times the product of another commit (provisa/, rust/ and what they depend on) with
# the bench of --ref: the same run before and after a change. --parts makes only some tables of the
# stage "nested", and with it the second half is left to a run of its own. The whole nested comparison is
#
#   demo/named/perf/bench/timing.sh --ref SHA --stages nested --product hasura --machine n2-standard-32
#
# and the rounds with and without the child keys' indexes against PostGraphile
#
#   demo/named/perf/bench/timing.sh --ref SHA --stages nested-index --product postgraphile \
#     --machine n2-standard-32
#
# --hours is the VM's run limit: 4 by default, longer for a run that does not fit (the scale-factor-10
# engine comparison, 3 rounds, takes --hours 7; maintainer 2026-12-17). The engine stage's timed
# rounds stop starting 40 minutes before the VM's end, as at 4 h (200 of 240 minutes).
#
# "lean-rounds" is the published GraphQL comparison in rounds (REQ-2396, amended 2026-12-15): the
# lean timing of trips_N and zone_trips_N, uncached, and the mix with its variables drawn per
# request, each round a competitor_timing.py step of its own on one VM; "no-index-rounds" the same
# on the database without the child keys' indexes. --rounds '1 2 3' by default. timing_rounds.py
# makes the tables with each figure's 95% interval and verdict (margin.py). Each is a VM of its own:
#
#   demo/named/perf/bench/timing.sh --ref SHA --stages lean-rounds --machine n2-standard-32 --hours 6
#   demo/named/perf/bench/timing.sh --ref SHA --stages no-index-rounds --machine n2-standard-32 \
#     --hours 6
#
# The VM is created, used and deleted by spot-bench.sh (Spot, --hours max run, termination DELETE, a
# trap that deletes it on any exit and lists instances and disks afterwards). Results land in
# $OUT/fetched/out/{setup,smoke-STAGE,STAGE}/, the second half of "nested" in $OUT/detail/fetched/out.
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
SPOT_BENCH=${SPOT_BENCH:-$HOME/.provisa-agent/lead/spot-template/spot-bench.sh}
RAW_TARGETS=""; TIMING_ARGS=""; NESTED_ARGS=""; REF=""; MACHINE=n2-standard-16; MEM_LIMIT=16g; MONTHS="2024-01"; PRODUCTS=""; PRODUCT_REF=""; STAGES="lean observed"
PARTS="lean restricted audited compile flags statements"
SCALE=1
ROUNDS='1 2 3'
HOURS=4
ZONES=""
SOME=""  # --parts was given
while [ $# -gt 0 ]; do case $1 in
  --ref) REF=$2; shift 2;; --machine) MACHINE=$2; shift 2;; --mem-limit) MEM_LIMIT=$2; shift 2;;
  --product-ref) PRODUCT_REF=$2; shift 2;;
  --parts) PARTS=$2; SOME=1; shift 2;;
  --rounds) ROUNDS=$2; shift 2;;
  --stages) STAGES=$2; shift 2;; --scale) SCALE=$2; shift 2;; --hours) HOURS=$2; shift 2;;
  --zones) ZONES=$2; shift 2;;
  --targets) RAW_TARGETS=$2; shift 2;;
  --timing-args) TIMING_ARGS=$2; shift 2;;
  --nested-args) NESTED_ARGS=$2; shift 2;;
  --months) MONTHS=$2; shift 2;; --product) PRODUCTS="$PRODUCTS --product $2"; shift 2;;
  *) echo "bad arg $1"; exit 2;; esac; done
[ -n "$REF" ] || { echo "--ref SHA is required (a pushed commit)"; exit 2; }
for stage in $STAGES; do case $stage in lean|observed|no-index|features|roles|pgjson|scaling|nested|nested-detail|nested-scaling|nested-index|nested-index-wide|nested-no-index|nested-no-index-wide|nested-few-rows|nested-index-more|nested-index-cpus|raw|raw-sources|cores|nested-smoke|engines|mixed|lean-rounds|no-index-rounds) ;; *) echo "bad stage $stage"; exit 2;; esac; done
[ -n "$STAGES" ] || { echo "--stages names no stage"; exit 2; }
case " $STAGES " in *" nested"*)
  [ -n "$PRODUCTS" ] || { echo "a nested stage needs one or more of --product hasura, --product postgraphile, --product apollo"; exit 2; }
  case "$PRODUCTS" in *postgraphile*|*apollo*) case " $STAGES " in *" nested "*|*" nested-detail "*|*" nested-index-more "*|*" nested-index-cpus "*)
    echo "the stages nested, nested-detail, nested-index-more and nested-index-cpus are of Hasura alone (nested_bench.ONLY_WITH)"; exit 2;;
  esac;; esac;;
esac
DATE=$(date +%Y%m%d)
OUT=${OUT:-$HOME/provisa-agent-logs/bench-timing-$DATE-$(date +%H%M%S)}

vm() {
  # vm OUT STAGES [FILE]: one VM for these stages, FILE copied to its home
  local out=$1 stages=$2 also=${3:-}
  mkdir -p "$out"
  { printf 'PARTS=%q\n' "$PARTS"
    [ -z "$RAW_TARGETS" ] || printf 'RAW_TARGETS=%q\n' "$RAW_TARGETS"
    printf 'TIMING_ARGS=%q\n' "$TIMING_ARGS"
    printf 'NESTED_ARGS=%q\n' "$NESTED_ARGS"
    printf 'ROUNDS=%q\n' "$ROUNDS"
    printf 'MEM_LIMIT=%q\nMONTHS=%q\nPRODUCTS=%q\nSTAGES=%q\nPRODUCT_REF=%q\nSCALE=%q\nHOURS=%q\n' \
      "$MEM_LIMIT" "$MONTHS" "$PRODUCTS" "$stages" "$PRODUCT_REF" "$SCALE" "$HOURS"
    cat "$HERE/timing-job.sh"; } > "$out/timing-job.sh"
  BENCH_VM_NAME=provisa-bench-timing-$DATE-$(date +%H%M%S) "$SPOT_BENCH" script \
    --script "$out/timing-job.sh" --ref "$REF" --machine "$MACHINE" --disk-gb 100 --hours "$HOURS" --out "$out" \
    ${also:+--also "$also"} ${ZONES:+--zones "$ZONES"}
}

detail() {
  # detail TABLES_DIR OUT: the second half of "nested" over the nested-PART.json below TABLES_DIR
  local held=$2/tables
  mkdir -p "$held"
  find "$1" -name 'nested-*.json' -not -path '*smoke*' -exec cp {} "$held/" \;
  # The table of a part that failed holds only some of its rows: the second half makes it again.
  if [ -f "$1/rc" ]; then
    sed -nE 's/^(nested-[a-z]+) rc=[1-9].*/\1/p' "$1/rc" | while read -r part; do rm -f "$held/$part.json"; done
  fi
  [ -f "$held/nested-lean.json" ] || { echo "$1 holds no table of the nested run"; return 1; }
  COPYFILE_DISABLE=1 tar -czf "$2/nested-tables.tgz" -C "$held" .
  vm "$2" nested-detail "$2/nested-tables.tgz"
}

case $STAGES in
nested)
  vm "$OUT" nested
  [ -n "$SOME" ] || detail "$OUT/fetched/out" "$OUT/detail";;
nested-detail)
  detail "${TABLES:?TABLES=DIR holds the tables of the stage nested}" "$OUT";;
*) vm "$OUT" "$STAGES";;
esac
