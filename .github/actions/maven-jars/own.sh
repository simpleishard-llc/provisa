#!/usr/bin/env bash
# own.sh <file>...: whether this ref saves its own copy of a cache entry made from those files, as
# the step output `save`. main saves what it made. Any other ref saves only when one of the files is
# not main's, so branches do not fill the 10 GB store with copies of the entry main keeps.
# Shared by the maven-jars and python-runtime-wheels actions. Needs GH_TOKEN.
set -euo pipefail
save=true
if [ "$GITHUB_REF" != refs/heads/main ]; then
  save=false
  for file in "$@"; do
    ours="$(git rev-parse "HEAD:$file")"
    # The directory's listing: empty for a file main does not have, whose entry main does not keep.
    mains="$(gh api "repos/$GITHUB_REPOSITORY/contents/${file%/*}?ref=main" \
      --jq ".[] | select(.path == \"$file\") | .sha")"
    if [ "$ours" != "$mains" ]; then save=true; fi
  done
fi
echo "save=$save" | tee -a "$GITHUB_OUTPUT"
