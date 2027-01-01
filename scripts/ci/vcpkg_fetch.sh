#!/usr/bin/env bash
# Fetch one vcpkg source file: vcpkg's asset source, called for every file it downloads
# (X_VCPKG_ASSET_SOURCES="x-script,...", set by scripts/ci/build_pg_extensions.sh).
#
#   vcpkg_fetch.sh <url> <sha512> <dst>
#
# archive.apache.org refuses CI at times: vcpkg calls curl's error 35 "not transient" and stops
# (Build PG Extensions run 52559601953: apache-arrow-27.0.0.tar.gz and thrift-0.25.0.tar.gz, two
# extras lost). So the sources that do not come from GitHub are held in this repository's draft
# release "vcpkg-sources" (seen only with write access), each as an asset named by its SHA-512 and
# shared by every platform and major. A held file is read from there; the file's own site is asked
# only for one that is not held, tried again with a pause, and the file is then held. GitHub's own
# sources are fetched from GitHub, which serves the held ones too.
#
# On a failure vcpkg makes its own attempt at the file's URLs, a port's mirrors included. vcpkg
# shows nothing of a script that worked: what was done goes to $VCPKG_FETCH_LOG.
set -euo pipefail

URL="$1" SHA="$2" DST="$3"
STORE=vcpkg-sources
REPO="${GITHUB_REPOSITORY:?}"  # named: the working directory is inside vcpkg's own clone
PAUSE="${VCPKG_FETCH_PAUSE:-20}"
TRIES=5

say() { echo "$*" >> "${VCPKG_FETCH_LOG:?}"; }
again() {  # $@ a command: run until it succeeds, with a longer pause each time
  local n
  for ((n = 1; n <= TRIES; n++)); do
    "$@" 2>> "$VCPKG_FETCH_LOG" && return 0
    say "attempt $n of $TRIES failed: $1 for $URL"
    [ "$n" = "$TRIES" ] || sleep $((PAUSE * n))
  done
  return 1
}
checked() { echo "$SHA  $DST" | shasum -a 512 -c - > /dev/null; }
origin() {
  curl -fsSL --connect-timeout 30 --speed-limit 1024 --speed-time 60 -o "$DST" "$URL" && checked
}
list_held() { HELD="$(gh release view "$STORE" --repo "$REPO" --json assets --jq '.assets[].name')"; }
read_held() {
  gh release download "$STORE" --repo "$REPO" --pattern "$SHA" --output "$DST" --clobber && checked
}
is_held() { grep -qx "$SHA" <<< "$HELD"; }
hold() {
  local named; named="$(mktemp -d)/$SHA"  # an asset takes its file's name
  cp "$DST" "$named"
  # Another target may have put the same file there first; then it is held.
  gh release upload "$STORE" "$named" --repo "$REPO" || { list_held && is_held; }
}

case "$URL" in
  https://github.com/*|https://codeload.github.com/*|https://raw.githubusercontent.com/*)
    again origin || { say "FAIL: $URL"; exit 1; }
    say "github: $URL"
    exit 0 ;;
esac

again list_held || { say "FAIL: cannot read the held sources ($STORE)"; exit 1; }
if is_held; then
  again read_held || { say "FAIL: cannot read the held $URL"; exit 1; }
  say "held: $URL"
  exit 0
fi
again origin || { say "FAIL: $URL"; exit 1; }
say "origin: $URL"
if again hold; then
  say "now held: $URL"
else
  # The build has its file; the next build asks the site again, and says so here.
  say "::warning title=vcpkg source not held::$URL could not be added to the release $STORE"
fi
