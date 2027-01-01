#!/usr/bin/env bash
# image.sh <local tag>: puts the zaychik image of this checkout's zaychik/, for this runner's
# platform, on the runner under <local tag> (REQ-1989).
#
# The image is kept in the project's own registry under a tag made of what it is built from:
#   ghcr.io/simpleishard-llc/provisa-zaychik:src-<git tree of zaychik/>-<amd64|arm64>
# (the package is public: a pull needs no sign-in). A tag already there is pulled, so an unchanged
# zaychik/ is never built again, on any ref. Only an absent one is built, by Maven, and pushed. A
# registry that does not answer fails here (published_image.sh): it is never taken for an absent tag.
#
# PUSH_TOKEN signs in to push. It is empty in a run with no push rights (a fork, which GitHub gives
# no secrets): that run builds the image and does not push it, as REQ-1989's job states.
set -euo pipefail

if [[ $# -ne 1 ]]; then
  echo "usage: $0 <local tag>" >&2
  exit 2
fi
local_tag="$1"
root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)"

tree="$(git rev-parse HEAD:zaychik)"
arch="$(docker version --format '{{.Server.Arch}}')"
case "$arch" in
amd64 | arm64) ;;
*)
  echo "::error::no zaychik image is kept for platform '$arch'" >&2
  exit 1
  ;;
esac
ref="ghcr.io/simpleishard-llc/provisa-zaychik:src-$tree-$arch"

# Its own output is this script's business, not the calling step's.
answer="$(GITHUB_OUTPUT='' bash "$root/scripts/ci/published_image.sh" "$ref")"
echo "$ref: ${answer%%$'\n'*}"

case "$answer" in
present*)
  docker pull --platform "linux/$arch" "$ref"
  ;;
absent)
  docker build --platform "linux/$arch" --provenance=false -t "$ref" "$root/zaychik"
  if [[ -n "$PUSH_TOKEN" ]]; then
    printf '%s' "$PUSH_TOKEN" | docker login ghcr.io -u "$GITHUB_ACTOR" --password-stdin
    docker push "$ref"
  else
    echo "::notice::$ref was built and not pushed: this run has no push token"
  fi
  ;;
*)
  echo "::error::published_image.sh answered '$answer' for $ref" >&2
  exit 1
  ;;
esac
docker tag "$ref" "$local_tag"
