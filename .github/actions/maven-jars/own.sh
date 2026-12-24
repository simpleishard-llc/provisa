#!/usr/bin/env bash
# own.sh <file>...: whether this ref saves its own copy of a cache entry made from those files, as
# the step output `save`. main and release/* save what they made: a release reads no sibling's cache,
# so once main's entry is evicted it would ask Maven Central on every run (UI e2e run 50922134576).
# Any other ref saves only when one of the files is not main's, so branches do not fill the 10 GB
# store with copies of the entry main keeps.
# Shared by the maven-jars and python-runtime-wheels actions. Needs GH_TOKEN.
# A tag saves none: no other ref can read its entry.
set -euo pipefail
save=true
case "$GITHUB_REF" in
refs/heads/main | refs/heads/release/*) ;;
refs/tags/*) save=false ;;
*)
  save=false
  for file in "$@"; do
    ours="$(git rev-parse "HEAD:$file")"
    # The directory's listing: empty for a file main does not have, whose entry main does not keep.
    mains="$(gh api "repos/$GITHUB_REPOSITORY/contents/${file%/*}?ref=main" \
      --jq ".[] | select(.path == \"$file\") | .sha")"
    if [ "$ours" != "$mains" ]; then save=true; fi
  done
  ;;
esac
echo "save=$save" | tee -a "$GITHUB_OUTPUT"
