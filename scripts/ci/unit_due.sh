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
# unit_due.sh: whether this Unit Tests run has anything to test (REQ-1989, REQ-1759). Writes run=true
# when it has. When it has not, it cancels the run and writes nothing, so the run ends as cancelled
# and never as a success: whatever looks for a tested commit by success or failure passes it over.
# A dispatch and a pull request always run. A scheduled run has nothing to test when every file
# changed since the newest finished run on the branch is documentation (docs/, *.md, mkdocs.yml). A
# finished run is a success or a failure that wrote a junit, as in unit_seconds.sh: one that ended
# before its shards tested nothing. Needs GH_TOKEN (actions: write), GITHUB_REPOSITORY,
# GITHUB_EVENT_NAME, GITHUB_REF_NAME and GITHUB_RUN_ID.
set -euo pipefail

run_suite() {
  echo "the suite runs: $1" >&2
  echo "run=true"
  exit 0
}

case "$GITHUB_EVENT_NAME" in
  workflow_dispatch | pull_request) run_suite "a $GITHUB_EVENT_NAME always does" ;;
  schedule) ;;
  *) echo "::error::unit_due.sh: no rule for the event $GITHUB_EVENT_NAME" >&2; exit 1 ;;
esac

# An answer GitHub does not give runs the suite, here and below (REQ-1989 skips it only when nothing
# but documentation changed, and that is then not known). The reason is in the log.
finished=$(gh run list -R "$GITHUB_REPOSITORY" --workflow unit-tests.yml --branch "$GITHUB_REF_NAME" \
  --status completed --limit 100 --json databaseId,event,headSha,conclusion \
  -q '.[] | select(.conclusion == "success" or .conclusion == "failure")
    | select(.event != "pull_request") | "\(.databaseId) \(.headSha)"') \
  || run_suite "GitHub did not list the earlier runs"
base=""
while read -r run sha; do
  [ -n "$run" ] || continue
  wrote=$(gh api "repos/$GITHUB_REPOSITORY/actions/runs/$run/artifacts?per_page=100" \
    -q '[.artifacts[] | select(.name | startswith("unit-junit-"))] | length') \
    || run_suite "GitHub did not list the artifacts of run $run"
  if [ "$wrote" -gt 0 ]; then base=$sha; break; fi
done <<< "$finished"
[ -n "$base" ] || run_suite "no finished run on $GITHUB_REF_NAME"
git fetch --quiet --depth=1 origin "$base" || run_suite "commit $base could not be fetched"
# --no-renames: code moved into docs/ is a change to the code it left.
changed=$(git diff --no-renames --name-only "$base" HEAD -- . ':!docs/' ':!*.md' ':!/mkdocs.yml')
[ -z "$changed" ] || run_suite "changed since run $run ($base):"$'\n'"$changed"

echo "::notice::Nothing but documentation changed since run $run ($base): this run is cancelled" >&2
gh run cancel "$GITHUB_RUN_ID" -R "$GITHUB_REPOSITORY" >&2 || run_suite "GitHub refused the cancel"
# The runner ends this step here. Going on without run=true would end the run as a success.
sleep 120
run_suite "the cancel did not arrive"
