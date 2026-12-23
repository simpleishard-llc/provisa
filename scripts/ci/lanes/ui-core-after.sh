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
# The core UI lane, after Playwright, whatever its outcome (lane.yml `after`).
#
#   ui-core-after.sh <playwright json report>
#
# Run by the core UI lane (ui-e2e-core.yml), which is passed no live warehouse's credentials, so
# steps 2 and 3 do nothing there (maintainer 2026-10-29), and by the nightly warehouse UI job
# (integration-suite-lanes.yml warehouse-ui), which is.
#
# 1. Names every test that did not execute (never counted as passed).
# 2. Deletes this run's Fabric workspace (its warehouse with it), then its capacity (the prepare
#    script made them; maintainer 2026-11-10, "Paid cloud resources", and 2026-11-21, per-run
#    workspace), and reads each back gone, whatever the spec's outcome; one still there fails the
#    step, and it says so.
# 3. Leaves the Databricks SQL warehouse stopped and the Snowflake warehouse suspended, for the
#    same reason: the cloud-warehouse spec's seed wakes the Databricks warehouse and its statements
#    resume Snowflake's, and nothing in the spec stops either (other workers may still be reading
#    when one finishes). A warehouse that does not end stopped or suspended fails the step
#    (REQ-254: compute a test starts or resumes is stopped again). No other run uses this
#    compute meanwhile: the job holds the live-cloud-warehouses concurrency group, which the
#    integration suite's warehouse lane holds too (integration-suite-lanes.yml), so a stop here
#    never takes the compute from under another run, and another run's queries never restart it.
# 4. Removes the credential files the prepare script wrote.
# Each step runs even when an earlier one failed; the script fails if any did.
set -euo pipefail
set +x

status=0

# 0. Prints each failed test's error-context.md (its page as an accessibility snapshot at the
#    failure), so a failure is read in the log without downloading the report artifact.
for f in test-results/*/error-context.md; do
  [ -f "$f" ] || continue
  echo "=== $f"
  cat "$f"
done
# ...and the steps each was in when it stopped, from its trace: a timeout names no step, and an
# error its cleanup raised on the closed context replaces the one the step threw.
python3 "$(dirname "$0")/playwright_trace_steps.py" test-results || status=1

python3 "$(dirname "$0")/playwright_not_executed.py" "${1:?the Playwright JSON report}" || status=1

if [ -n "${FABRIC_RESOURCE_GROUP:-}" ] && [ -n "${FABRIC_CAPACITY_NAME:-}" ]; then
  ( cd "$GITHUB_WORKSPACE" && uv run python scripts/fabric_e2e.py down ) \
    || { echo "::error::this run's Fabric workspace or capacity could not be confirmed deleted: check it, it may be billing"; status=1; }
fi

if [ -n "${DATABRICKS_SERVER_HOSTNAME:-}" ] && [ -n "${DATABRICKS_HTTP_PATH:-}" ] && [ -n "${DATABRICKS_TOKEN:-}" ]; then
  ( cd "$GITHUB_WORKSPACE" && uv run python -c \
      "from tests.integration.databricks_warehouse import stop_warehouse as s, warehouse_state as w; s(); print('the Databricks warehouse is', w())" ) \
    || { echo "::error::the Databricks warehouse could not be confirmed stopped: check it, it may be billing"; status=1; }
fi

if [ -n "${SNOWFLAKE_ACCOUNT:-}" ] && [ -n "${SNOWFLAKE_USER:-}" ] && [ -n "${SNOWFLAKE_PASSWORD:-}" ]; then
  ( cd "$GITHUB_WORKSPACE" && uv run python -c \
      "import os; from tests.integration.snowflake_warehouse import suspend_warehouse as s; print('the Snowflake warehouse is', s(os.environ['SNOWFLAKE_WAREHOUSE']))" ) \
    || { echo "::error::the Snowflake warehouse could not be confirmed suspended: check it, it may be billing"; status=1; }
fi

rm -rf "${RUNNER_TEMP:?}/lane-credentials" || status=1

exit "$status"
