#!/usr/bin/env bash
# own.sh <pin file> <pins.py> <line>: whether this ref saves its own copy of a pinned cache entry,
# as the step output `save`. main saves what it staged. Any other ref saves only under a key main
# does not hold: <pins.py> prints <line> for this checkout's <pin file>, and the ref saves unless it
# prints the same for main's, read from the repository, not from a clone this job may not have.
# Shared by the pgwire-bundles and trino-plugins actions. Needs GH_TOKEN.
set -euo pipefail
pin_file=$1 pins=$2 line=$3
save=true
if [ "$GITHUB_REF" != refs/heads/main ]; then
  gh api -H "Accept: application/vnd.github.raw+json" \
    "repos/$GITHUB_REPOSITORY/contents/$pin_file?ref=main" > "$RUNNER_TEMP/main-pins"
  main="$(python3 "$pins" < "$RUNNER_TEMP/main-pins")"
  if grep -qxF -- "$line" <<< "$main"; then save=false; fi
fi
echo "save=$save" | tee -a "$GITHUB_OUTPUT"
