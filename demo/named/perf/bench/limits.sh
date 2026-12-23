#!/bin/bash
# The competitor limits probe at scale (REQ-2396) on one Spot VM: competitor_limits.py brings up the
# bench PostgreSQL, the competitors (each with the same memory limit) and Provisa (in a cgroup with
# that limit), loads the TLC months, and probes each product past 2 GiB of answer.
#
#   demo/named/perf/bench/limits.sh --ref SHA [--machine n2-highmem-8] [--mem-limit 16g]
#                                   [--redis-mem-limit 8g]  (Provisa's external Redis's own)
#                                   [--months '2024-01 ... 2024-07'] [--product P ...]
#                                   [--to-table P ...]  (P doubles past 2 GiB to the whole table)
#
# The VM is created, used and deleted by spot-bench.sh (Spot, 4 h max run, termination DELETE, a
# trap that deletes it on any exit and lists instances and disks afterwards). Results land in
# $OUT/fetched/out/{setup,smoke,probe}/.
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
SPOT_BENCH=${SPOT_BENCH:-$HOME/.provisa-agent/lead/spot-template/spot-bench.sh}
REF=""; MACHINE=n2-highmem-8; MEM_LIMIT=16g; REDIS_MEM_LIMIT=8g
MONTHS="2024-01 2024-02 2024-03 2024-04 2024-05 2024-06 2024-07"; PRODUCTS=""
while [ $# -gt 0 ]; do case $1 in
  --ref) REF=$2; shift 2;; --machine) MACHINE=$2; shift 2;; --mem-limit) MEM_LIMIT=$2; shift 2;;
  --redis-mem-limit) REDIS_MEM_LIMIT=$2; shift 2;;
  --months) MONTHS=$2; shift 2;; --product) PRODUCTS="$PRODUCTS --product $2"; shift 2;;
  --to-table) PRODUCTS="$PRODUCTS --to-table $2"; shift 2;;
  *) echo "bad arg $1"; exit 2;; esac; done
[ -n "$REF" ] || { echo "--ref SHA is required (a pushed commit)"; exit 2; }
DATE=$(date +%Y%m%d)
NAME=provisa-bench-limits-$DATE-$(date +%H%M%S)
OUT=${OUT:-$HOME/provisa-agent-logs/bench-limits-$DATE-$(date +%H%M%S)}
mkdir -p "$OUT"
JOB=$OUT/limits-job.sh
{ printf 'MEM_LIMIT=%q\nREDIS_MEM_LIMIT=%q\nMONTHS=%q\nPRODUCTS=%q\n' "$MEM_LIMIT" "$REDIS_MEM_LIMIT" "$MONTHS" "$PRODUCTS"; cat "$HERE/limits-job.sh"; } > "$JOB"
BENCH_VM_NAME=$NAME "$SPOT_BENCH" script --script "$JOB" --ref "$REF" --machine "$MACHINE" \
  --disk-gb 200 --out "$OUT"
