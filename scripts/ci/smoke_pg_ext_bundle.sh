#!/usr/bin/env bash
# Copyright (c) 2026 Kenneth Stott
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# Smoke-test a tree scripts/ci/build_pg_extensions.sh just built, with nothing of the build tree
# present (as on a user's machine): the build's own PostgreSQL install, and the libpq in it, is moved
# aside for the run and put back afterwards (the CI cache saves it).
#
# Usage: smoke_pg_ext_bundle.sh <tree> <pg-version> <pgserver|plain> [smoke_pg_extensions.py args]
#   pgserver  the tree loads into pgserver's PostgreSQL (16), the embedded tier's
#   plain     the tree loads into a clean install of the PostgreSQL it was built against, made from
#             the build's configured source tree (another major, or a platform pgserver has no
#             wheel for)
set -euo pipefail

tree=$1 pg_version=$2 mode=$3
shift 3
cache="${PROVISA_FDW_CACHE:-$HOME/.cache/provisa-fdw}"
prefix="$cache/pg${pg_version//./}"
args=()
case "$mode" in
  pgserver)
    python -m pip install -q pixeltable-pgserver==0.5.1 ;;
  plain)
    runtime="${RUNNER_TEMP:?}/pg-runtime-$pg_version"
    rm -rf "$runtime"
    # The core server only: no contrib, no extension, nothing the tree is meant to bring.
    make -C "$cache/postgresql-$pg_version" install DESTDIR="$runtime" >/dev/null
    if [ "$(uname)" = Darwin ]; then
      # The runtime's client programs (initdb, pg_ctl, psql) load libpq by the absolute
      # install name of the build prefix, which is moved aside below: point them at the runtime's
      # own libpq. Only the client programs link libpq; the server and the tree's modules do not
      # see this. Dry run 46744098356, darwin-arm64-pg17: "initdb failed: dyld: Library not
      # loaded: .../pg1712/lib/libpq.5.dylib".
      for f in "$runtime$prefix"/bin/*; do
        old="$(otool -L "$f" | awk -v p="$prefix/lib/libpq" 'index($1, p) == 1 {print $1}')"
        [ -n "$old" ] || continue
        install_name_tool -change "$old" "@executable_path/../lib/$(basename "$old")" "$f"
        codesign -f -s - "$f"
      done
    fi
    args=(--pginstall "$runtime$prefix") ;;
  *) echo "mode must be pgserver or plain, not $mode"; exit 2 ;;
esac
# faker and pyyaml: the fake functions PL/Python runs (REQ-1494), as uv.lock pins them.
python -m pip install -q asyncpg pyyaml faker==40.41.0

mv "$prefix" "$prefix.moved-aside"
trap 'mv "$prefix.moved-aside" "$prefix"' EXIT
python scripts/ci/smoke_pg_extensions.py "$tree" ${args[@]+"${args[@]}"} "$@"
