#!/usr/bin/env bash
# Copyright (c) 2026 Kenneth Stott
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# Whether a release's image tag is already in the registry (REQ-1989): a release version is
# published once, and a re-run of the release (after a partial publish, as 516's run 48795516364)
# never overwrites it. The push step runs only when this says absent.
#
#   published_image.sh <image>:<tag>
#
# Prints "present <digest>" or "absent", and writes present=true|false to $GITHUB_OUTPUT when set.
# Any other registry answer (sign-in refused, the registry unreachable) fails: an image is never
# pushed over a tag nobody could read.
set -euo pipefail

if [[ $# -ne 1 || "$1" != *:* ]]; then
  echo "usage: $0 <image>:<tag>" >&2
  exit 2
fi
ref="$1"

if answer="$(docker buildx imagetools inspect "$ref" --format '{{json .Manifest.Digest}}' 2>&1)"; then
  digest="${answer//\"/}"
  echo "present $digest"
  echo "::notice::$ref is already published ($digest); a release version is never pushed over"
  present=true
elif grep -qiE ': not found|manifest unknown' <<<"$answer"; then
  echo "absent"
  present=false
else
  echo "::error::$ref: the registry did not say whether the tag exists: $answer" >&2
  exit 1
fi

if [[ -n "${GITHUB_OUTPUT:-}" ]]; then
  echo "present=$present" >>"$GITHUB_OUTPUT"
fi
