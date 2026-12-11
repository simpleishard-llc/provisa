#!/bin/bash
# The timed competitor run (REQ-2396, claim 1) on one Spot VM: competitor_timing.py brings up the
# bench PostgreSQL, the competitors and Provisa on a whole-core split (PostgreSQL, the product under
# test and the load generator on cores of their own; every product on the same cores and memory
# limit), loads the TLC months, gates on equal rows, then times every product.
#
#   demo/named/perf/bench/timing.sh --ref SHA [--machine n2-standard-16] [--mem-limit 16g]
#                                   [--months '2024-01'] [--product P ...]
#
# The VM is created, used and deleted by spot-bench.sh (Spot, 4 h max run, termination DELETE, a
# trap that deletes it on any exit and lists instances and disks afterwards). Results land in
# $OUT/fetched/out/{setup,smoke,timing}/.
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
SPOT_BENCH=${SPOT_BENCH:-$HOME/.provisa-agent/lead/spot-template/spot-bench.sh}
REF=""; MACHINE=n2-standard-16; MEM_LIMIT=16g; MONTHS="2024-01"; PRODUCTS=""
while [ $# -gt 0 ]; do case $1 in
  --ref) REF=$2; shift 2;; --machine) MACHINE=$2; shift 2;; --mem-limit) MEM_LIMIT=$2; shift 2;;
  --months) MONTHS=$2; shift 2;; --product) PRODUCTS="$PRODUCTS --product $2"; shift 2;;
  *) echo "bad arg $1"; exit 2;; esac; done
[ -n "$REF" ] || { echo "--ref SHA is required (a pushed commit)"; exit 2; }
DATE=$(date +%Y%m%d)
NAME=provisa-bench-timing-$DATE-$(date +%H%M%S)
OUT=${OUT:-$HOME/provisa-agent-logs/bench-timing-$DATE-$(date +%H%M%S)}
mkdir -p "$OUT"
JOB=$OUT/timing-job.sh
{ printf 'MEM_LIMIT=%q\nMONTHS=%q\nPRODUCTS=%q\n' "$MEM_LIMIT" "$MONTHS" "$PRODUCTS"; cat "$HERE/timing-job.sh"; } > "$JOB"
BENCH_VM_NAME=$NAME "$SPOT_BENCH" script --script "$JOB" --ref "$REF" --machine "$MACHINE" \
  --disk-gb 100 --out "$OUT"
