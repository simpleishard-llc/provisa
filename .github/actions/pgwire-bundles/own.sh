#!/usr/bin/env bash
# own.sh <pin file> <pins.py> <line>: whether this ref saves its own copy of a pinned cache entry,
# as the step output `save`. main and release/* save what they staged: a release reads no sibling's
# cache, so once main's entry is evicted it would ask Maven Central on every run (UI e2e run
# 50922134576: HTTP 429). Any other ref saves only under a key main does not hold: <pins.py> prints
# <line> for this checkout's <pin file>, and the ref saves unless it prints the same for main's, read
# from the repository, not from a clone this job may not have.
# Shared by the pgwire-bundles and trino-plugins actions. Needs GH_TOKEN.
# A tag saves none: no other ref can read its entry.
set -euo pipefail
pin_file=$1 pins=$2 line=$3
save=true
case "$GITHUB_REF" in
refs/heads/main | refs/heads/release/*) ;;
refs/tags/*) save=false ;;
*)
  gh api -H "Accept: application/vnd.github.raw+json" \
    "repos/$GITHUB_REPOSITORY/contents/$pin_file?ref=main" > "$RUNNER_TEMP/main-pins"
  main="$(python3 "$pins" < "$RUNNER_TEMP/main-pins")"
  if grep -qxF -- "$line" <<< "$main"; then save=false; fi
  ;;
esac
echo "save=$save" | tee -a "$GITHUB_OUTPUT"
