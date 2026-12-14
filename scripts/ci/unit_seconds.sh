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
# unit_seconds.sh OUT: the seconds each unit test file took in the newest green Unit Tests run, for
# the shards of every workflow that splits tests/unit (unit_shard.py). Needs GH_TOKEN (actions: read)
# and GITHUB_REPOSITORY.
#
# The newest green run on any branch, not main's: each push to main cancels the run before it, so
# main went over six hours without a green run while 36 test files landed. A file with no record counts
# as the mean file (3.4 s); one of them took 218 s, and its shard 21:52 (run 49197486083). A branch
# merges main before its run. A release line and a pull request may be far from main, so their runs
# are left out.
set -euo pipefail

out=$1
run=$(gh run list -R "$GITHUB_REPOSITORY" --workflow unit-tests.yml --status success --limit 50 \
  --json databaseId,event,headBranch \
  -q '[.[] | select(.event != "pull_request" and (.headBranch | startswith("release/") | not))][0].databaseId // empty')
[ -n "$run" ] || { echo "::error::no successful Unit Tests run to take the times from"; exit 1; }
echo "times from run $run"
junit=$(mktemp -d)
gh run download "$run" -R "$GITHUB_REPOSITORY" --pattern 'unit-junit-*' --dir "$junit"
python3 scripts/ci/unit_shard.py timings "$out" "$junit"/*/unit-junit.xml
