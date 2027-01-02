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
# rust_changed.sh: writes run=true or run=false, whether this Unit Tests run runs the Rust crates'
# tests. A dispatch (every night's is one, nightly-main.yml) runs them always. A pull request runs them
# when Rust files differ from its base, and a scheduled run when they differ from the branch's newest
# green run: the run before it is not enough, since a red one would turn green on the next run that
# touches no Rust. A scheduled run with nothing to test is no green run: it ends as cancelled
# (unit_due.sh). Needs GH_TOKEN (actions: read), GITHUB_REPOSITORY,
# GITHUB_EVENT_NAME, GITHUB_REF_NAME and, for a pull request, PR_BASE.
set -euo pipefail

case "$GITHUB_EVENT_NAME" in
  workflow_dispatch) echo "run=true"; exit 0 ;;
  pull_request) base=$PR_BASE ;;
  schedule)
    base=$(gh run list -R "$GITHUB_REPOSITORY" --workflow unit-tests.yml --branch "$GITHUB_REF_NAME" \
      --status success --limit 1 --json headSha -q '.[0].headSha // empty')
    # No green run yet: nothing has passed these files, so they run.
    [ -n "$base" ] || { echo "run=true"; exit 0; }
    ;;
  *) echo "::error::rust_changed.sh: no rule for the event $GITHUB_EVENT_NAME" >&2; exit 1 ;;
esac
git fetch --quiet --depth=1 origin "$base"
changed=$(git diff --name-only "$base" HEAD -- rust .github/workflows/unit-tests.yml)
echo "Rust files changed since $base: ${changed:-none}" >&2
if [ -n "$changed" ]; then echo "run=true"; else echo "run=false"; fi
