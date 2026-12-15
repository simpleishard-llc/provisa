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
# pgjdbc's own suite (conformance-drivers.yml), run in its unpacked source:
#
#   pgjdbc_suite.sh <source directory>
#
# Gradle resolves the build's plugins and libraries from Maven Central before it runs any test, and
# one 429 there ended the job with no test run (run 49092703753). A build refused that way before any
# test ran is started again after each wait of PGJDBC_FETCH_WAITS_S; what it had fetched is kept in
# ~/.gradle. Nothing else is started again: not a suite that ran, whose failing tests are data
# (driver_suite.py reads them), and not a build that failed for another reason.
#
# Exit status 0 when the suite wrote its results, 1 when no test ran.
set -euo pipefail

cd "$1"
log=$(mktemp)
trap 'rm -f "$log"' EXIT
read -ra waits <<<"$PGJDBC_FETCH_WAITS_S"

attempt=0
while true; do
  # Autostyle stays on: with every style check skipped pgjdbc registers no `style` task, and
  # benchmarks/build.gradle.kts, which names it, does not compile. :postgresql:test runs none
  # of autostyle's tasks.
  ./gradlew --no-daemon --no-parallel --continue :postgresql:test \
    -PskipCheckstyle -PskipForbiddenApis -PskipJavadoc -PskipOpenrewrite \
    -Porg.gradle.java.installations.auto-download=false \
    "-Djunit.jupiter.execution.timeout.default=$PGJDBC_TEST_TIMEOUT" 2>&1 | tee "$log" || true
  if compgen -G "pgjdbc/build/test-results/test/*.xml" >/dev/null; then
    exit 0
  fi
  if ! grep -qE "Received status code (429|502|503|504) from server" "$log"; then
    echo "::error::pgjdbc's build failed before any test ran"
    exit 1
  fi
  if [ "$attempt" -ge "${#waits[@]}" ]; then
    echo "::error::pgjdbc's dependencies were refused by their repository $((attempt + 1)) times; no test ran"
    exit 1
  fi
  echo "A dependency was refused by its repository; asking again in ${waits[$attempt]} s"
  sleep "${waits[$attempt]}"
  attempt=$((attempt + 1))
done
