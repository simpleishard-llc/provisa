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
# Fails when a file:line target of a targeted Playwright run selects no test in its lane.
#
#   require-line-targets.sh "<targets>" <the lane's selection: --project=..., -g ...>
#
# Run from provisa-ui, before Playwright. The lanes pass --pass-with-no-tests, since a job or a
# shard may hold none of the named specs; a line no test starts at (the test moved) then ran
# nothing and passed (run 50815826758: e2e/demo-tour-walk.spec.ts:266, the test at :285). Each
# target is listed on its own, so one that matches does not hide one that does not, and against
# every project of the lane without its shard, so a test another job runs still counts. A
# whole-file target is not checked: it may hold no test for the lane.
set -euo pipefail

read -ra targets <<< "$1"
shift

status=0
# The + form: macOS's bash 3.2 calls an empty array unset under `set -u`.
for target in ${targets[@]+"${targets[@]}"}; do
  [[ "$target" == *:* ]] || continue
  # `--list` runs nothing: no global setup, no web server. It exits 1 when it selects no test.
  if ! npx playwright test --list --reporter=list "$@" "$target"; then
    echo "::error::$target selects no test in this lane ($*)"
    status=1
  fi
done
exit "$status"
