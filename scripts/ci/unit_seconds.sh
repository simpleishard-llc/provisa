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
# runs, the median of them, for the shards of every workflow that splits tests/unit (unit_shard.py).
# Needs GH_TOKEN (actions: read) and GITHUB_REPOSITORY.
#
# Several runs: one run's time for a file is one machine's, and the same files took a shard half
# again as long on another. Red runs too: their shards write the same junit, and for fourteen hours
# every run was red, so the split that overfilled a shard (run 51506489200) was dealt again each time.
# On any branch, not only main: a file with no record counts as the mean file, one of them took 218 s
# and its shard 21:52 (run 49197486083), and a branch merges main before its run. A release line and
# a pull request may be far from main, so their runs are left out; so are a cancelled run
# (one with nothing to test ends so, unit_due.sh) and one that ended before its shards wrote a junit.
set -euo pipefail

out=$1
want=5
candidates=$(gh run list -R "$GITHUB_REPOSITORY" --workflow unit-tests.yml --status completed --limit 100 \
  --json databaseId,event,headBranch,conclusion \
  -q '.[] | select(.conclusion == "success" or .conclusion == "failure")
    | select(.event != "pull_request" and (.headBranch | startswith("release/") | not)) | .databaseId')
junit=$(mktemp -d)
runs=()
for run in $candidates; do
  [ "${#runs[@]}" -lt "$want" ] || break
  wrote=$(gh api "repos/$GITHUB_REPOSITORY/actions/runs/$run/artifacts?per_page=100" \
    -q '[.artifacts[] | select(.name | startswith("unit-junit-")) | select(.expired | not)] | length')
  [ "$wrote" -gt 0 ] || continue
  gh run download "$run" -R "$GITHUB_REPOSITORY" --pattern 'unit-junit-*' --dir "$junit/$run"
  runs+=("$run")
done
[ "${#runs[@]}" -gt 0 ] || { echo "::error::no finished Unit Tests run to take the times from"; exit 1; }
echo "times from runs ${runs[*]}"
python3 scripts/ci/unit_shard.py timings "$out" "${runs[@]/#/$junit/}"
