#!/usr/bin/env bash
# Copyright (c) 2026 Kenneth Stott
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
#
# unit_seconds.sh OUT: the seconds each unit test file took in the five newest finished Unit Tests
# runs, the median of those that had the file as it is here, for the shards of every workflow that
# splits tests/unit (unit_shard.py).
# Needs GH_TOKEN (actions: read) and GITHUB_REPOSITORY.
#
# Several runs: one run's time for a file is one machine's, and the same files took a shard half
# again as long on another. Red runs too: their shards write the same junit, and for fourteen hours
# every run was red, so the split that overfilled a shard (run 51506489200) was dealt again each time.
# On any branch, not only main: a file with no record counts as the mean file, one of them took 218 s
# and its shard 21:52 (run 49197486083), and a branch merges main before its run. A release line and
# a pull request may be far from main, so their runs are left out; so are a cancelled run
# (one with nothing to test ends so, unit_due.sh) and one that ended before its shards wrote a junit.
#
# Beside each run's junit goes tree.tsv, the git blob of every file under tests/unit at its commit: a
# branch that grew a file from 55 s to 1,011 had it dealt as 55, the median of runs from before, and
# its shard took 21:55 (run 53283399702).
set -euo pipefail

out=$1
want=5
candidates=$(gh run list -R "$GITHUB_REPOSITORY" --workflow unit-tests.yml --status completed --limit 100 \
  --json databaseId,event,headBranch,headSha,conclusion \
  -q '.[] | select(.conclusion == "success" or .conclusion == "failure")
    | select(.event != "pull_request" and (.headBranch | startswith("release/") | not)) | "\(.databaseId) \(.headSha)"')
junit=$(mktemp -d)
runs=()
while read -r run sha; do
  [ -n "$run" ] || continue
  [ "${#runs[@]}" -lt "$want" ] || break
  wrote=$(gh api "repos/$GITHUB_REPOSITORY/actions/runs/$run/artifacts?per_page=100" \
    -q '[.artifacts[] | select(.name | startswith("unit-junit-")) | select(.expired | not)] | length')
  [ "$wrote" -gt 0 ] || continue
  gh run download "$run" -R "$GITHUB_REPOSITORY" --pattern 'unit-junit-*' --dir "$junit/$run"
  gh api "repos/$GITHUB_REPOSITORY/git/trees/$sha?recursive=1" \
    -q 'if .truncated then error("the file listing was cut short") else .tree[] end
      | select(.type == "blob" and (.path | startswith("tests/unit/"))) | "\(.sha)\t\(.path)"' \
    > "$junit/$run/tree.tsv"
  runs+=("$run")
done <<< "$candidates"
[ "${#runs[@]}" -gt 0 ] || { echo "::error::no finished Unit Tests run to take the times from"; exit 1; }
echo "times from runs ${runs[*]}"
python3 scripts/ci/unit_shard.py timings "$out" "${runs[@]/#/$junit/}"
