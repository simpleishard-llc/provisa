#!/usr/bin/env bash
# Build pg_duckdb (v1.2.3 embeds DuckDB v2.0.1) against a cached PG source build, so the artifact
# drops into a PostgreSQL of the same major (pgserver's embedded 16.11 for the PG 16 bundle). Long
# build: compiles DuckDB. Proven install route is the same as file_fdw/postgres_fdw
# (scripts/prove_embedded_fdw.sh).
set -euo pipefail

CACHE="${PROVISA_FDW_CACHE:-$HOME/.cache/provisa-fdw}"
# PG_VERSION names the cached build (scripts/ci/build_pg_extensions.sh passes its own); 16.11 is
# pgserver's, the version this script was written against when run by hand.
PG_VERSION="${PG_VERSION:-16.11}"
PREFIX="$CACHE/pg${PG_VERSION//./}"
PGC="$PREFIX/bin/pg_config"
[ -x "$PGC" ] || { echo "FAIL: cached PG $PG_VERSION not built at $PREFIX (run prove_embedded_fdw.sh first)"; exit 1; }

# pg_duckdb calls ExecCheckOneRelPerms from v1.1.0 on (src/pgduckdb_planner.cpp), which PostgreSQL
# declares from 16.10 on: v1.1.x needs pixeltable-pgserver's 16.11, not pgserver 0.1.4's 16.2 (REQ-901).
# v1.2.1 is the first release whose DuckDB (v2.0.1) carries Brotli 1.2.1's decoder fix
# (CVE-2026-111497): an outside Parquet file reaches that decoder, so no earlier tag is built.
TAG="${PG_DUCKDB_TAG:-v1.2.3}"
# The extensions compiled in follow the tag's DuckDB: httpfs at the commit that pg_duckdb release
# pins (third_party/pg_duckdb_extensions.cmake), iceberg at the commit that DuckDB release pins
# (.github/config/extensions/iceberg.cmake), since pg_duckdb pins none, and avro at the commit that
# DuckDB release pins (avro.cmake): iceberg reads its manifests through it.
case "$TAG" in
  v1.2.3)  # DuckDB v2.0.1
    HTTPFS=f71cfdb4bff85b9e15b1f3b842d9aa395aff0167
    AVRO=4176191c961fe5c0763976b8b869e30ba0e93054
    ICEBERG=f979b5b28a044c49c38a26636ac01bc1f7047fa5 ;;
  *) echo "FAIL: no extension pins for pg_duckdb $TAG"; exit 1 ;;
esac
# Per PG major: a tree compiled against one major's headers must never be reused for another.
SRC="$CACHE/pg_duckdb-$TAG-pg${PG_VERSION%%.*}"
echo "== 1. clone pg_duckdb $TAG + duckdb submodule (shallow) =="
if [ ! -d "$SRC/.git" ]; then
  git clone --depth 1 --branch "$TAG" --recurse-submodules --shallow-submodules \
    https://github.com/duckdb/pg_duckdb "$SRC"
fi

# Pin the DuckDB extensions compiled into pg_duckdb (reproducible builds): file readers + object
# storage (httpfs) + iceberg. iceberg's aws-sdk-cpp/roaring and avro's codecs come from vcpkg.
# DuckDB 2.0 builds what duckdb_extension_load names and links in only what
# duckdb_extension_statically_link names: an extension left out of it would be downloaded at run
# time. The order is the order they start in: iceberg needs parquet and avro there first.
cat > "$SRC/third_party/pg_duckdb_extensions.cmake" <<EOF
duckdb_extension_load(avro
    GIT_URL https://github.com/duckdb/duckdb-avro
    GIT_TAG $AVRO
    SUBMODULES "third_party/avro-c"
    APPLY_PATCHES
)
duckdb_extension_load(parquet)
duckdb_extension_load(json)
duckdb_extension_load(icu)
duckdb_extension_load(httpfs
    GIT_URL https://github.com/duckdb/duckdb-httpfs
    GIT_TAG $HTTPFS
)
duckdb_extension_load(iceberg
    GIT_URL https://github.com/duckdb/duckdb-iceberg
    GIT_TAG $ICEBERG
)
duckdb_extension_statically_link(avro parquet json icu httpfs iceberg)
EOF

echo "== 2. build pg_duckdb against cached PG $PG_VERSION ($("$PGC" --version)) =="
cd "$SRC"
export PG_CONFIG="$PGC"
# DuckDB's httpfs extension (S3/HTTP reach) needs OpenSSL; macOS ships only LibreSSL headers.
# CMake FindOpenSSL honors OPENSSL_ROOT_DIR from the environment.
for o in /opt/homebrew/opt/openssl@3 "$HOME/homebrew/opt/openssl@3" /usr/local/opt/openssl@3; do
  [ -e "$o/lib/libcrypto.dylib" ] && { export OPENSSL_ROOT_DIR="$o"; break; }
done
echo "OPENSSL_ROOT_DIR=${OPENSSL_ROOT_DIR:-<none found>}"
# CMake 4 removed compatibility with cmake_minimum_required(<3.5); some extensions (delta + vendored
# deps) still declare an old minimum. This flag tells CMake 4 to treat them as requesting 3.5 policies.
export CMAKE_POLICY_VERSION_MINIMUM=3.5
# Keep a contaminating conda out of CMake's package search.
export CMAKE_IGNORE_PREFIX_PATH=/opt/miniconda3
PATH=$(printf '%s' "$PATH" | tr ':' '\n' | grep -v miniconda | paste -sd: -)
export PATH
# vcpkg supplies out-of-tree extension deps in isolation (iceberg -> aws-sdk-cpp[sso,sts], roaring;
# avro -> jansson and the codecs; httpfs -> curl, openssl), static. pg_duckdb's Makefile clears the
# vcpkg variables for the shared-libduckdb build this bundle ships and turns DuckDB's extension build
# (which merges the extensions' vcpkg manifests) off, so that line is given on make's command line.
VCPKG_TOOLCHAIN="$HOME/vcpkg/scripts/buildsystems/vcpkg.cmake"
[ -f "$VCPKG_TOOLCHAIN" ] || { echo "FAIL: no vcpkg at $HOME/vcpkg (iceberg's dependencies come from it)"; exit 1; }
VCPKG_TARGET_TRIPLET="${VCPKG_TARGET_TRIPLET:-arm64-osx}"
export VCPKG_ROOT="$HOME/vcpkg"
DEPS_ENV="DUCKDB_NEW_EXTENSION_BUILD=1 VCPKG_TOOLCHAIN_PATH=$VCPKG_TOOLCHAIN VCPKG_TARGET_TRIPLET=$VCPKG_TARGET_TRIPLET"
echo "DuckDB build: $DEPS_ENV"
# pg_duckdb links liblz4/libzstd/libcrypto that macOS doesn't ship; clang/ld resolve -l via LIBRARY_PATH.
LP=""
for lib in lz4 zstd openssl@3; do
  for base in /opt/homebrew/opt "$HOME/homebrew/opt" /usr/local/opt; do
    [ -d "$base/$lib/lib" ] && { LP="$LP:$base/$lib/lib"; break; }
  done
done
export LIBRARY_PATH="${LP#:}${LIBRARY_PATH:+:$LIBRARY_PATH}"
echo "LIBRARY_PATH=$LIBRARY_PATH"
# -j: build DuckDB + pg_duckdb; this is the ~20-30 min step.
# The compiler output goes to a file because it is tens of thousands of lines. Under `set -e` a
# failing make then exited with the whole diagnosis still on the runner's disk and nothing in the
# CI log but the exit code — so every failure has to print its own tail before it propagates.
run_make() { "$@" >> "$CACHE/pgduckdb-build.log" 2>&1 || {
  echo "FAIL: $* (exit $?) — last 80 lines of $CACHE/pgduckdb-build.log:"; tail -80 "$CACHE/pgduckdb-build.log"; exit 1; }; }
: > "$CACHE/pgduckdb-build.log"
run_make make -j"$(sysctl -n hw.ncpu 2>/dev/null || nproc)" PG_CONFIG="$PGC" DUCKDB_DEPS_ENV="$DEPS_ENV"
run_make make install PG_CONFIG="$PGC" DUCKDB_DEPS_ENV="$DEPS_ENV"

echo "== 3. verify artifacts installed into the cached prefix =="
PKGLIB="$("$PGC" --pkglibdir)"; EXT="$("$PGC" --sharedir)/extension"
for e in dylib so; do [ -e "$PKGLIB/pg_duckdb.$e" ] && SO="$PKGLIB/pg_duckdb.$e"; done
[ -n "${SO:-}" ] || { echo "FAIL: pg_duckdb.{dylib,so} not found in $PKGLIB"; tail -30 "$CACHE/pgduckdb-build.log"; exit 1; }
file "$SO"
ls -la "$SO"; ls "$EXT"/pg_duckdb* 2>/dev/null
echo "== BUILD OK: $SO =="
