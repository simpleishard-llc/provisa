#!/usr/bin/env bash
# Build the embedded-Postgres extension/FDW bundle for ONE platform and emit a checksummed manifest.
#
# Produces, into $OUT (default dist/pg-ext/<bundle>):
#   lib/<name>.<so|dylib>            the extension binaries (relocated: @loader_path / $ORIGIN)
#   share/extension/<name>.control   + <name>--*.sql
#   manifest.json                    one row per artifact: {name,key,file,sha256,os,arch,pg_major,
#                                     runtime_deps,redistribution}
#
# Members (the OOTB set we build; each is smoke-tested by the caller/CI, not here):
#   core contrib : file_fdw, postgres_fdw, fuzzystrmatch (no external runtime dep)
#   external fdw : sqlite_fdw (system libsqlite3), mysql_fdw (with MariaDB Connector/C, built here)
#   pg_duckdb    : csv/parquet/json + httpfs + iceberg, via scripts/build_pg_duckdb.sh (vcpkg)
#   pg_clickhouse: built from source (github.com/ClickHouse/pg_clickhouse release zip — no apt/
#                  PGDG package exists, confirmed; live-verified working, REQ-1870)
#   plpython3    : PL/Python (plpython3u), built against python-build-standalone CPython 3.12 --
#                  the interpreter the Provisa installers ship. It links libpython3.12 by name and
#                  the bundle does not ship it: staging links the running interpreter's libpython
#                  beside it (provisa.pg_extensions.staging), so PL/Python runs the interpreter that
#                  holds provisa and faker -- the pg engine's fake functions (REQ-1494).
#   extras       : parquet_fdw, parquet_s3_fdw (Arrow/Parquet C++ and aws-sdk-cpp from vcpkg, linked
#                  static), pg_analytics (paradedb, pgrx). Each is built ALONE
#                  with PG_EXT_ONLY=<name> (its own CI job, so one extra's build error never hides
#                  another's) into dist/pg-ext-extra/<name>-<bundle>; a bundle build merges the extra
#                  trees named in EXTRA_TREES (a directory of them) into the platform bundle.
#   wrappers     : NOT in the bundle. Supabase's prebuilt .deb needs GLIBCXX_3.4.32 (built for
#                  Ubuntu 24.04), above every other module's floor, so it never loaded where the
#                  bundle runs. It returns once built from source (pgrx) inside that floor (REQ-1871).
#
# <bundle> is <os>-<arch> for PostgreSQL 16 (pgserver's major: the embedded tier stages it by that
# name) and <os>-<arch>-pg<major> for any other major (an operator's own PostgreSQL, REQ-1873).
#
# macOS path is proven on this repo's dev machine; the Linux path is CI-targeted (patchelf/$ORIGIN,
# apt-provided client libs) — build it in an OLD-glibc container so the .so loads broadly.
set -euo pipefail

PG_VERSION="${PG_VERSION:-16.11}"                # pixeltable-pgserver 0.5.1's bundled PG
PG_MAJOR="${PG_VERSION%%.*}"
ONLY="${PG_EXT_ONLY:-}"                          # build one extra alone (see "extras" above)
case "$ONLY" in
  ""|parquet_fdw|parquet_s3_fdw|pg_analytics) ;;
  *) echo "unknown PG_EXT_ONLY=$ONLY (parquet_fdw | parquet_s3_fdw | pg_analytics)"; exit 1 ;;
esac
PGDUCKDB_TAG="${PG_DUCKDB_TAG:-v1.2.3}"
CACHE="${PROVISA_FDW_CACHE:-$HOME/.cache/provisa-fdw}"
PREFIX="$CACHE/pg${PG_VERSION//./}"              # cached PG-from-source install (headers + pg_config)
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"

case "$(uname -s)" in
  Darwin) OS=darwin; SUF=dylib ;;
  Linux)  OS=linux;  SUF=so ;;
  *) echo "unsupported OS $(uname -s)"; exit 1 ;;
esac
case "$(uname -m)" in
  arm64|aarch64) ARCH=arm64 ;;
  x86_64|amd64)  ARCH=x64 ;;
  *) echo "unsupported arch $(uname -m)"; exit 1 ;;
esac
# Intel (x86_64) macOS is not a supported platform (REQ-227, REQ-898; maintainer 2026-12-11).
if [ "$OS-$ARCH" = darwin-x64 ]; then
  echo "Intel (x86_64) macOS is not a supported platform: provisa-pg-ext builds for Apple silicon only"
  exit 1
fi
BUNDLE="$OS-$ARCH"
[ "$PG_MAJOR" = 16 ] || BUNDLE="$OS-$ARCH-pg$PG_MAJOR"
if [ -n "$ONLY" ]; then
  OUT="${OUT:-$ROOT/dist/pg-ext-extra/$ONLY-$BUNDLE}"
else
  OUT="${OUT:-$ROOT/dist/pg-ext/$BUNDLE}"
fi
NPROC="$( (command -v nproc >/dev/null && nproc) || sysctl -n hw.ncpu )"

# In CI every source vcpkg downloads (the extras' and pg_duckdb's) goes through vcpkg_fetch.sh, which
# reads those not on GitHub from the set this repository holds; vcpkg checks each file's SHA-512.
# What it did is printed when the build ends, failed or not. A build by hand downloads as vcpkg does.
if [ -n "${GITHUB_REPOSITORY:-}" ]; then
  mkdir -p "$CACHE"
  export VCPKG_FETCH_LOG="$CACHE/vcpkg-fetch.log"
  : > "$VCPKG_FETCH_LOG"
  trap 'echo "== where vcpkg read its sources =="; cat "$VCPKG_FETCH_LOG"' EXIT
  export X_VCPKG_ASSET_SOURCES="x-script,bash $ROOT/scripts/ci/vcpkg_fetch.sh {url} {sha512} {dst}"
fi

echo "== build PG $PG_VERSION from source (minimal) + core contrib (file_fdw, postgres_fdw) =="
PREFIX_FRESH=0
if [ ! -x "$PREFIX/bin/pg_config" ]; then
  PREFIX_FRESH=1
  mkdir -p "$CACHE"; SRC="$CACHE/postgresql-$PG_VERSION"
  [ -d "$SRC" ] || { curl -fsSL "https://ftp.postgresql.org/pub/source/v$PG_VERSION/postgresql-$PG_VERSION.tar.bz2" | tar xj -C "$CACHE"; }
  ( cd "$SRC"
    ./configure --without-icu --without-readline --without-zlib --without-gssapi --prefix="$PREFIX" >/dev/null
    make -j"$NPROC" >/dev/null && make install >/dev/null
    make -C contrib/file_fdw install >/dev/null && make -C contrib/postgres_fdw install >/dev/null )
fi
PGC="$PREFIX/bin/pg_config"; PKGLIB="$("$PGC" --pkglibdir)"; EXTDIR="$("$PGC" --sharedir)/extension"
# REQ-2281: fuzzystrmatch scores an entity's fuzzy candidates on the pg engine (levenshtein). Built
# beside a cached PG install as well, which predates it.
if [ ! -e "$PKGLIB/fuzzystrmatch.$SUF" ]; then
  SRC="$CACHE/postgresql-$PG_VERSION"
  [ -d "$SRC" ] || { curl -fsSL "https://ftp.postgresql.org/pub/source/v$PG_VERSION/postgresql-$PG_VERSION.tar.bz2" | tar xj -C "$CACHE"; }
  [ -e "$SRC/GNUmakefile" ] || ( cd "$SRC" && ./configure --without-icu --without-readline --without-zlib --without-gssapi --prefix="$PREFIX" >/dev/null )
  make -C "$SRC/contrib/fuzzystrmatch" install >/dev/null
fi
# The files of the core install, recorded once: an extra's members are what its build adds beyond
# them (PG_EXT_ONLY), on a fresh prefix and on a cached one alike.
BASE_LIST="$PREFIX.core-files"
if [ ! -e "$BASE_LIST" ]; then
  # A prefix restored from a cache without its list may already hold an extra's files: no list can
  # be taken from it.
  [ -z "$ONLY" ] || [ "$PREFIX_FRESH" = 1 ] \
    || { echo "FAIL: $PREFIX was restored without $BASE_LIST; clear that cache entry"; exit 1; }
  ( cd "$PREFIX" && find . \( -type f -o -type l \) | sort ) > "$BASE_LIST"
fi

build_external_fdw() {  # $1 repo, $2 make-vars...
  local name="$1" repo="$2"; shift 2
  local src="$CACHE/$name-pg$PG_MAJOR"  # per major: objects built against another's headers never reused
  [ -d "$src/.git" ] || git clone --depth 1 "$repo" "$src"
  make -C "$src" USE_PGXS=1 PG_CONFIG="$PGC" "$@" >/dev/null
  make -C "$src" USE_PGXS=1 PG_CONFIG="$PGC" install "$@" >/dev/null
}
if [ -z "$ONLY" ]; then
echo "== build sqlite_fdw (system libsqlite3) =="
SDK="$( (command -v xcrun >/dev/null && xcrun --show-sdk-path) || echo /usr )"
build_external_fdw sqlite_fdw https://github.com/pgspider/sqlite_fdw "SQLITE_INCLUDE=-I$SDK/usr/include" "SQLITE_LIB=-lsqlite3" || true
echo "== build MariaDB Connector/C (LGPL), the client library mysql_fdw loads =="
# mysql_fdw dlopens lib<client>.<suf> at load time; the bundle ships this build of it, with its auth
# plugins compiled in (a dynamic plugin is loaded from a directory fixed at build time) and nothing
# beyond OpenSSL linked: no remote_io (curl), no GSSAPI, no zstd, bundled zlib.
MCC_TAG="${MARIADB_CC_TAG:-v3.4.9}"
MCC_SRC="$CACHE/mariadb-connector-c-${MCC_TAG#v}"
MCC_PREFIX="$CACHE/mariadb-cc-${MCC_TAG#v}"
if [ ! -x "$MCC_PREFIX/bin/mariadb_config" ]; then
  [ -d "$MCC_SRC" ] || git clone -q --depth 1 --branch "$MCC_TAG" \
    https://github.com/mariadb-corporation/mariadb-connector-c "$MCC_SRC"
  MCC_SSL=()
  [ "$OS" = darwin ] && MCC_SSL=(-DOPENSSL_ROOT_DIR="$(brew --prefix openssl@3)")
  cmake -S "$MCC_SRC" -B "$MCC_SRC/build" -DCMAKE_BUILD_TYPE=Release \
    -DCMAKE_INSTALL_PREFIX="$MCC_PREFIX" -DWITH_SSL=OPENSSL "${MCC_SSL[@]}" \
    -DWITH_UNIT_TESTS=OFF -DWITH_CURL=OFF -DWITH_EXTERNAL_ZLIB=OFF \
    -DCLIENT_PLUGIN_DIALOG=STATIC -DCLIENT_PLUGIN_CLIENT_ED25519=STATIC \
    -DCLIENT_PLUGIN_CACHING_SHA2_PASSWORD=STATIC -DCLIENT_PLUGIN_SHA256_PASSWORD=STATIC \
    -DCLIENT_PLUGIN_PARSEC=STATIC -DCLIENT_PLUGIN_MYSQL_CLEAR_PASSWORD=STATIC \
    -DCLIENT_PLUGIN_AUTH_GSSAPI_CLIENT=OFF -DCLIENT_PLUGIN_REMOTE_IO=OFF \
    -DCLIENT_PLUGIN_ZSTD=OFF -DCLIENT_PLUGIN_REPLICATION=OFF >/dev/null
  cmake --build "$MCC_SRC/build" -j"$NPROC" >/dev/null
  cmake --install "$MCC_SRC/build" >/dev/null
fi
echo "== build mysql_fdw (against that Connector/C) =="
# A cached tree may hold objects compiled against another client's headers; make cannot tell.
[ ! -d "$CACHE/mysql_fdw-pg$PG_MAJOR/.git" ] || make -C "$CACHE/mysql_fdw-pg$PG_MAJOR" USE_PGXS=1 PG_CONFIG="$PGC" clean >/dev/null
build_external_fdw mysql_fdw https://github.com/EnterpriseDB/mysql_fdw \
  "MYSQL_CONFIG=$MCC_PREFIX/bin/mariadb_config"

echo "== build plpython3 (PL/Python) against python-build-standalone CPython 3.12 =="
# REQ-1494: the pg engine's fake functions are PL/Python calling the same Python as the embedded
# DuckDB engine. Built out of tree (VPATH) so the minimal core build above is untouched.
PBS_RELEASE="${PBS_RELEASE:-20250612}"
PBS_PYTHON="${PBS_PYTHON:-3.12.11}"
case "$OS-$ARCH" in
  darwin-arm64) PBS_TRIPLE=aarch64-apple-darwin ;;
  linux-x64)    PBS_TRIPLE=x86_64-unknown-linux-gnu ;;
  linux-arm64)  PBS_TRIPLE=aarch64-unknown-linux-gnu ;;
  *) echo "no python-build-standalone build for $OS-$ARCH"; exit 1 ;;
esac
PBS_DIR="$CACHE/pbs-$PBS_PYTHON-$PBS_RELEASE-$PBS_TRIPLE"
if [ ! -x "$PBS_DIR/python/bin/python3" ]; then
  mkdir -p "$PBS_DIR"
  # Release assets come through the REST API (gh), never their github.com download URL: github.com's
  # edge caches that URL's redirect, whose signed URL can arrive expired (HTTP 618 jwt:expired; see
  # provisa/runtime_deps/github_release.py).
  gh release download "$PBS_RELEASE" --repo astral-sh/python-build-standalone \
    --pattern "cpython-$PBS_PYTHON+$PBS_RELEASE-$PBS_TRIPLE-install_only.tar.gz" --output - \
    | tar xz -C "$PBS_DIR"
fi
# python-build-standalone records the prefix it was BUILT at ("/install") in its sysconfig data, so
# PostgreSQL's configure looks for libpython in /install/lib and stops with "could not find shared
# library for Python". Point the recorded prefix at where this copy actually lives.
perl -pi -e "s#\"/install#\"$PBS_DIR/python#g" "$PBS_DIR"/python/lib/python3.12/_sysconfigdata_*.py
PY_BUILD="$CACHE/postgresql-$PG_VERSION-plpython"
if [ ! -e "$PKGLIB/plpython3.$SUF" ]; then
  rm -rf "$PY_BUILD"; mkdir -p "$PY_BUILD"
  ( cd "$PY_BUILD"
    "$CACHE/postgresql-$PG_VERSION/configure" --without-icu --without-readline --without-zlib \
      --without-gssapi --with-python PYTHON="$PBS_DIR/python/bin/python3" --prefix="$PREFIX" >/dev/null
    make -C src/backend generated-headers >/dev/null
    # On darwin an in-tree module links with -bundle_loader against src/backend/postgres, which this
    # out-of-tree build never makes; it resolves against the postgres the core build installed.
    PLPY_MAKE=(); [ "$OS" = darwin ] && PLPY_MAKE=("BE_DLLLIBS=-bundle_loader $PREFIX/bin/postgres")
    make -C src/pl/plpython "${PLPY_MAKE[@]}" >/dev/null && make -C src/pl/plpython "${PLPY_MAKE[@]}" install >/dev/null )
fi

echo "== build pg_duckdb (vcpkg: csv/parquet/json + httpfs + iceberg) =="
PG_VERSION="$PG_VERSION" PG_DUCKDB_TAG="$PGDUCKDB_TAG" PROVISA_FDW_CACHE="$CACHE" bash "$ROOT/scripts/build_pg_duckdb.sh"

PGCH_TAG="${PGCH_TAG:-v0.10.0}"
echo "== build pg_clickhouse (clickhouse-c client, live-verified REQ-1870) =="
PGCH_SRC="$CACHE/pg_clickhouse-${PGCH_TAG#v}"
if [ ! -d "$PGCH_SRC" ]; then
  gh release download "$PGCH_TAG" --repo ClickHouse/pg_clickhouse \
    --pattern "pg_clickhouse-${PGCH_TAG#v}.zip" --output "$CACHE/pg_clickhouse.zip" --clobber
  unzip -q -d "$CACHE" "$CACHE/pg_clickhouse.zip"
fi
# pg_clickhouse names PostgreSQL's regex type pg_regex_t, the name later 16.x minors gave regex_t;
# headers from before the rename still call it regex_t. Same type, renamed only.
PGCH_CPP=""
grep -q pg_regex_t "$("$PGC" --includedir-server)/regex/regex.h" || PGCH_CPP="-Dpg_regex_t=regex_t"
PGCH_ENV=()
if [ "$OS" = darwin ]; then
  # Homebrew's lz4/zstd/openssl@3 are not on the compiler's default search path on arm64.
  inc=""; lib=""
  for f in lz4 zstd openssl@3; do p="$(brew --prefix "$f")"; inc="$inc:$p/include"; lib="$lib:$p/lib"; done
  PGCH_ENV=(CPATH="${inc#:}" LIBRARY_PATH="${lib#:}")
fi
( cd "$PGCH_SRC" && env "${PGCH_ENV[@]}" make PG_CONFIG="$PGC" COPT="$PGCH_CPP" >/dev/null \
  && env "${PGCH_ENV[@]}" make PG_CONFIG="$PGC" COPT="$PGCH_CPP" install >/dev/null )
fi  # core members

# ---- extras: one per run (PG_EXT_ONLY) ----------------------------------------------------------
# Each build installs into the prefix; its members are the files it added beyond $BASE_LIST.
XLOG="$CACHE/extra-$ONLY-pg$PG_MAJOR.log"
run_logged() {  # the compiler output is long: print the tail of the log when a step fails
  "$@" >> "$XLOG" 2>&1 || { rc=$?; echo "FAIL: $* (exit $rc), last 120 lines of $XLOG:"; tail -120 "$XLOG"; exit "$rc"; }
}
vcpkg_install() {  # $@ vcpkg ports, for this platform's triplet, into $VCPKG_ROOT/installed
  [ -n "${VCPKG_TARGET_TRIPLET:-}" ] || { echo "FAIL: VCPKG_TARGET_TRIPLET is not set"; exit 1; }
  run_logged "$HOME/vcpkg/vcpkg" install --classic --triplet "$VCPKG_TARGET_TRIPLET" "$@"
}
vcpkg_version() {  # $1 port: the version installed for this triplet, without its port revision
  "$HOME/vcpkg/vcpkg" list --classic "$1" \
    | awk -v p="$1:$VCPKG_TARGET_TRIPLET" '$1 == p {sub(/#.*/, "", $2); print $2}'
}
require_fixed_brotli() {  # $1 what holds it, $2 its version
  # CVE-2026-111497: Brotli's decoder before 1.2.1 writes out of bounds, and an outside Parquet file
  # reaches it through every module that reads Parquet.
  [ -n "$2" ] || { echo "FAIL: no Brotli version read from $1"; exit 1; }
  [ "$(printf '%s\n' 1.2.1 "$2" | sort -V | head -1)" = 1.2.1 ] \
    || { echo "FAIL: $1 holds Brotli $2; 1.2.1 is the first with the fixed decoder (CVE-2026-111497)"; exit 1; }
  echo "  Brotli $2 ($1)"
}
cmake_link() {  # $1 CMake find_package lines, $2 static targets: their link line from vcpkg
  # The static link line of vcpkg packages as CMake resolves it. vcpkg deletes aws-sdk-cpp's
  # pkg-config files (dry run 46744098356, parquet_s3_fdw on every platform: "No package
  # 'aws-cpp-sdk-s3' found"), and Arrow's parquet.pc leaves out Parquet's own dependency thrift
  # (dry run 47196720668, parquet_fdw linux-x64: "undefined symbol:
  # _ZTIN6apache6thrift8protocol9TProtocolE"). Their CMake configs are complete: a probe module
  # linked against the targets gives the transitive archives (thrift, the codecs, aws-crt-cpp,
  # aws-c-*, s2n, curl, openssl, zlib) and system libraries/frameworks in link order.
  local probe="$CACHE/link-probe-$ONLY"
  rm -rf "$probe"; mkdir -p "$probe"
  cat > "$probe/CMakeLists.txt" <<CMAKE
cmake_minimum_required(VERSION 3.20)
project(link_probe CXX)
$1
file(WRITE "\${CMAKE_BINARY_DIR}/probe.cpp" "int probe() { return 0; }\n")
add_library(probe MODULE "\${CMAKE_BINARY_DIR}/probe.cpp")
target_link_libraries(probe PRIVATE $2)
CMAKE
  run_logged cmake -S "$probe" -B "$probe/build" -G "Unix Makefiles" -DCMAKE_BUILD_TYPE=Release \
    -DCMAKE_TOOLCHAIN_FILE="$HOME/vcpkg/scripts/buildsystems/vcpkg.cmake" \
    -DVCPKG_TARGET_TRIPLET="$VCPKG_TARGET_TRIPLET" >&2  # stdout is the link line
  # link.txt is "<c++> <flags> -o <module> <object> <libraries>": the libraries follow the object.
  awk '{for (i = 1; i <= NF; i++) if (f) print $i; else if ($i ~ /probe\.cpp\.o$/) f = 1}' \
    "$probe/build/CMakeFiles/probe.dir/link.txt" | awk '!/^-Wl,-rpath/' | tr '\n' ' '
}
arrow_fdw() {  # $1 name, $2 repo, $3 ref, $4 static link line; Arrow and Parquet linked static
  local name="$1" repo="$2" ref="$3" link="$4" src="$CACHE/$1-pg$PG_MAJOR"
  local vi="$HOME/vcpkg/installed/$VCPKG_TARGET_TRIPLET" cxxlib=-lstdc++
  [ "$OS" = darwin ] && cxxlib=-lc++
  if [ ! -d "$src/.git" ]; then
    git clone -q "$repo" "$src" && git -C "$src" checkout -q "$ref"
  fi
  # vcpkg's Arrow (26) needs C++20 of its users (dry run 46744098356, parquet_fdw linux-x64:
  # "arrow/array/data.h: error: 'span' in namespace 'std' does not name a template type"), and
  # parquet::arrow::FileReader::Make returns Result<unique_ptr<FileReader>> instead of filling an
  # out-parameter; so does parquet::arrow::OpenFile, whose out-parameter overload is gone
  # (dry run 47196720668, parquet_s3_fdw: "too many arguments to function
  # 'parquet::arrow::OpenFile'"). Neither pinned FDW builds against PostgreSQL 17 (dry run
  # 47196720668, parquet_fdw *-pg17: "common.cpp: too few arguments to function call, expected 3,
  # have 2"); behind PG_VERSION_NUM >= 170000, as parquet_s3_fdw 1.2.0 does it, the edits pass
  # PG 17's new arguments: MemoryContextMethods.alloc's flags (MCXT_ALLOC_NO_OOM keeps the NULL
  # return the caller turns into std::bad_alloc) and create_foreignscan_path's fdw_restrictinfo
  # (NIL). PG 17 also drops tuplestore_donestoring, a no-op macro since PG 8.x, so its calls go.
  # The edits are idempotent: a cached, already-edited checkout is left as it is.
  # No argument of a `find -exec ... {} +` may hold "{}" except the last: GNU find rejects it
  # ("Only one instance of {} is supported with -exec ... +", dry run 47841488112, every linux
  # parquet job), BSD find does not; so no perl s{...}{} with an empty brace replacement here.
  perl -pi -e 's/-std=c\+\+17/-std=c++20/' "$src/Makefile"
  find "$src" -maxdepth 2 -name '*.cpp' -exec perl -0pi -e '
    s{status\s*=\s*parquet::arrow::FileReader::Make\(\s*(arrow::default_memory_pool\(\)),\s*(parquet::ParquetFileReader::Open(?:File)?\(.*?\)),\s*&(\w+)\);}{{ auto made = parquet::arrow::FileReader::Make($1, $2); status = made.status(); if (status.ok()) $3 = std::move(made).ValueUnsafe(); }}gs;
    s{arrow::Status\s+status\s*=\s*parquet::arrow::OpenFile\(\s*([^;]*?),\s*&(\w+)\s*\);}{auto opened = parquet::arrow::OpenFile($1); arrow::Status status = opened.status(); if (status.ok()) $2 = std::move(opened).ValueUnsafe();}gs;
    s{status\s*=\s*parquet::arrow::OpenFile\(\s*([^;]*?),\s*&(\w+)\s*\);}{{ auto opened = parquet::arrow::OpenFile($1); status = opened.status(); if (status.ok()) $2 = std::move(opened).ValueUnsafe(); }}gs;
    s{context->methods->alloc\(context, size\)}{context->methods->alloc(context, size\n#if PG_VERSION_NUM >= 170000\n, MCXT_ALLOC_NO_OOM\n#endif\n)}g;
    s{(NULL,\s*/\*\s*no extra plan\s*\*/)(\s*\(List \*\))}{$1\n#if PG_VERSION_NUM >= 170000\nNIL, /* no fdw_restrictinfo list */\n#endif$2}g;
    s/^[ \t]*tuplestore_donestoring\([^;]*\);[ \t]*\n//mg' {} +
  left="$(find "$src" -maxdepth 2 -name '*.cpp' -exec perl -0ne \
    'print "$ARGV\n" if /(FileReader::Make|parquet::arrow::OpenFile)\([^;]*?,\s*&\w+\s*\)/s' {} +)"
  [ -z "$left" ] || { echo "FAIL: FileReader::Make/OpenFile out-parameter calls the edit did not rewrite: $left"; exit 1; }
  # parquet_s3_fdw (pinned v1.1.1) registers two of its GUCs under parquet_fdw's names, so the
  # second of the two modules a backend loads stops with "attempt to redefine parameter
  # \"parquet_fdw.enable_multifile\"" (Build PG Extensions run 48704291557, verify attached on
  # every platform: CREATE EXTENSION parquet_s3_fdw after parquet_fdw). Its GUCs take its own
  # prefix, as its parquet_s3_fdw.use_threads already does.
  if [ "$name" = parquet_s3_fdw ]; then
    perl -pi -e 's/"parquet_fdw\.(enable_multifile(?:_merge)?)"/"parquet_s3_fdw.$1"/g' "$src/src/parquet_fdw.c"
    left="$(grep -rn --include='*.c' --include='*.cpp' 'Define\w*Variable("parquet_fdw\.' "$src" || true)"
    [ -z "$left" ] || { echo "FAIL: parquet_s3_fdw still defines parquet_fdw's GUCs: $left"; exit 1; }
  fi
  # pg_analytics (v0.3.7) takes a foreign table for its own when the handler function is NAMED
  # parquet_fdw_handler, whatever its schema (src/fdw/handler.rs): with both extensions in one
  # database its event trigger fails parquet_fdw's CREATE FOREIGN TABLE ("files option is
  # required") and its executor hook sends the SELECTs to its DuckDB. parquet_fdw's SQL function
  # takes another name over the same C symbol.
  if [ "$name" = parquet_fdw ]; then
    perl -0pi -e "s/CREATE FUNCTION \Kparquet_fdw_handler(?=\(\))/adjust_parquet_fdw_handler/; s/RETURNS fdw_handler\s+AS 'MODULE_PATHNAME'\K(?!,)/, 'parquet_fdw_handler'/; s/\bHANDLER \Kparquet_fdw_handler/adjust_parquet_fdw_handler/" \
      "$src/parquet_fdw--0.1.sql"
    [ "$(grep -cE "^CREATE FUNCTION adjust_parquet_fdw_handler\(\)|^AS 'MODULE_PATHNAME', 'parquet_fdw_handler'|^  HANDLER adjust_parquet_fdw_handler" "$src/parquet_fdw--0.1.sql")" = 3 ] \
      || { echo "FAIL: parquet_fdw's handler was not renamed:"; cat "$src/parquet_fdw--0.1.sql"; exit 1; }
  fi
  # The Makefile's SHLIB_LINK (-larrow -lparquet, shared) becomes vcpkg's static archives. It is
  # edited in the Makefile, not set on make's command line: a command-line SHLIB_LINK also drops
  # PGXS's own `SHLIB_LINK += $(BE_DLLLIBS)`, the macOS `-bundle_loader <bindir>/postgres` that
  # resolves the backend's symbols (dry run 47196720668, parquet_fdw darwin: "_pg_strerror",
  # referenced from: Error::Error(char const*, ...) in reader.o ... symbol(s) not found").
  perl -0pi -e 's/^SHLIB_LINK\s*\+=.*\n//mg; s/^SHLIB_LINK\s*=.*$/SHLIB_LINK = \$(PROVISA_SHLIB_LINK)/mg' \
    "$src/Makefile"
  echo "  link: $link"
  # CPATH reaches the archives' headers from C and C++ alike.
  # PostgreSQL loads a module RTLD_GLOBAL. parquet_fdw and parquet_s3_fdw share source files, so
  # they define the same C and C++ symbols (enable_multifile, parquet_fdw_use_threads, the reader
  # and execution-state classes) with different layouts; on Linux the module loaded second would
  # bind its own references to the first one's definitions. -Bsymbolic binds each module's
  # references to its own definitions. (macOS's two-level namespace already does.)
  local symbolic=""
  [ "$OS" = linux ] && symbolic="-Wl,-Bsymbolic"
  run_logged env CPATH="$vi/include" make -C "$src" USE_PGXS=1 PG_CONFIG="$PGC" \
    PROVISA_SHLIB_LINK="-lm $symbolic $link $cxxlib"
  run_logged env CPATH="$vi/include" make -C "$src" USE_PGXS=1 PG_CONFIG="$PGC" \
    PROVISA_SHLIB_LINK="-lm $symbolic $link $cxxlib" install
  # Linux links a module with its backend symbols unresolved, so a static archive left off the link
  # line shows only when PostgreSQL loads the module. Nothing of a linked-in library may be left
  # undefined. (macOS resolves every symbol at link time against -bundle_loader.)
  if [ "$OS" = linux ]; then
    local so undef; so="$("$PGC" --pkglibdir)/$name.so"
    undef="$(nm -DC --undefined-only "$so")"
    if grep -E ' U ((apache|arrow|parquet|Aws|snappy|re2|absl|google|boost)::|(ZSTD_|LZ4_|LZ4F_|Brotli|BZ2_|aws_|s2n_|curl_|mi_|utf8proc_|EVP_|SSL_))' \
        <<< "$undef" > "$CACHE/undefined-$name.txt"; then
      echo "FAIL: $so leaves symbols of its static libraries undefined:"; head -40 "$CACHE/undefined-$name.txt"; exit 1
    fi
  fi
}
: > "$XLOG"
case "$ONLY" in
  parquet_fdw)
    echo "== build parquet_fdw (Apache Arrow/Parquet C++ from vcpkg, static) =="
    # The port links every codec (brotli, bzip2, lz4, snappy, zlib, zstd) as a plain dependency;
    # it has no codec features ("arrow has no feature named zstd", dry run 46717409445).
    vcpkg_install "arrow[core,parquet]"
    require_fixed_brotli "vcpkg's Arrow" "$(vcpkg_version brotli)"
    # Assigned first: a failing $(...) inside a command's arguments would not stop the script.
    link="$(cmake_link 'find_package(Parquet CONFIG REQUIRED)' \
      'Parquet::parquet_static Arrow::arrow_static')"
    arrow_fdw parquet_fdw https://github.com/adjust/parquet_fdw \
      "${PARQUET_FDW_REF:-d15664ebdcb1cbb759a7bb39fd26fb2fa2fff3ea}" "$link" ;;
  parquet_s3_fdw)
    echo "== build parquet_s3_fdw (Arrow/Parquet + aws-sdk-cpp s3 from vcpkg, static) =="
    vcpkg_install "arrow[core,parquet]" "aws-sdk-cpp[core,s3]"
    require_fixed_brotli "vcpkg's Arrow" "$(vcpkg_version brotli)"
    link="$(cmake_link 'find_package(Parquet CONFIG REQUIRED)
find_package(aws-cpp-sdk-core CONFIG REQUIRED)
find_package(aws-cpp-sdk-s3 CONFIG REQUIRED)' \
      'Parquet::parquet_static Arrow::arrow_static aws-cpp-sdk-s3 aws-cpp-sdk-core')"
    arrow_fdw parquet_s3_fdw https://github.com/pgspider/parquet_s3_fdw \
      "${PARQUET_S3_FDW_REF:-v1.1.1}" "$link" ;;
  pg_analytics)
    echo "== build pg_analytics (pgrx) =="
    src="$CACHE/pg_analytics-pg$PG_MAJOR"
    [ -d "$src/.git" ] || git clone -q --depth 1 --branch "${PG_ANALYTICS_TAG:-v0.3.7}" \
      https://github.com/paradedb/pg_analytics "$src"
    # paradedb's forks of duckdb-rs and wrappers are deleted (cargo: "revision c2f9e201... not
    # found", dry run 46717409445); the pinned commits are served by their upstreams, so the git
    # sources are repointed there and Cargo.lock keeps the same commits.
    perl -pi -e 's#github\.com/paradedb/duckdb-rs\.git#github.com/duckdb/duckdb-rs.git#g;
      s#github\.com/paradedb/wrappers\.git#github.com/supabase/wrappers.git#g' \
      "$src/Cargo.toml" "$src/tests/Cargo.toml" "$src/Cargo.lock"
    # pg_analytics compiles the DuckDB 1.1.1 that duckdb-rs carries as an archive, and no release of it
    # has Brotli 1.2.1's decoder fix (CVE-2026-111497): the archive is patched in a copy of duckdb-rs
    # at the commit Cargo.lock names, and cargo builds that copy.
    rs="$CACHE/duckdb-rs-fixed-brotli-pg$PG_MAJOR"
    rev="$(sed -n 's/.*duckdb-rs\.git?rev=[0-9a-f]*#\([0-9a-f]\{40\}\)".*/\1/p' "$src/Cargo.lock" | sort -u)"
    if [ ! -e "$rs/patched" ]; then
      [[ "$rev" =~ ^[0-9a-f]{40}$ ]] || { echo "FAIL: $src/Cargo.lock names no single duckdb-rs commit: $rev"; exit 1; }
      rm -rf "$rs"; git init -q "$rs"
      git -C "$rs" fetch -q --depth 1 https://github.com/duckdb/duckdb-rs.git "$rev"
      git -C "$rs" checkout -q FETCH_HEAD
      ( cd "$rs/crates/libduckdb-sys" && tar xzf duckdb.tar.gz \
        && patch -d duckdb -p1 --fuzz=0 < "$ROOT/packaging/pg-ext/patches/duckdb-1.1.1-brotli-cve-2026-111497.patch" \
        && COPYFILE_DISABLE=1 tar czf duckdb.tar.gz duckdb && rm -r duckdb )
      touch "$rs/patched"
    fi
    tar xzOf "$rs/crates/libduckdb-sys/duckdb.tar.gz" duckdb/third_party/brotli/dec/decode.cpp \
      | grep BROTLI_DECODER_ERROR_FORMAT_BLOCK_SWITCH > /dev/null \
      || { echo "FAIL: $rs still holds the unfixed Brotli decoder"; exit 1; }
    grep -q '^\[patch\."https://github.com/duckdb/duckdb-rs.git"\]' "$src/Cargo.toml" \
      || printf '\n[patch."https://github.com/duckdb/duckdb-rs.git"]\nduckdb = { path = "%s/crates/duckdb" }\n' "$rs" >> "$src/Cargo.toml"
    ( cd "$src" && cargo tree --no-default-features --features "pg$PG_MAJOR" -i libduckdb-sys ) > "$CACHE/duckdb-rs-tree.txt"
    grep -F "libduckdb-sys v1.1.1 ($rs/" "$CACHE/duckdb-rs-tree.txt" \
      || { echo "FAIL: pg_analytics does not build the patched DuckDB:"; cat "$CACHE/duckdb-rs-tree.txt"; exit 1; }
    # cargo-pgrx must be the version of the pgrx the extension pins.
    pgrx="$(sed -n 's/^pgrx = "=\{0,1\}\([0-9.]*\)".*/\1/p' "$src/Cargo.toml")"
    [ -n "$pgrx" ] || { echo "FAIL: no pgrx pin in $src/Cargo.toml"; exit 1; }
    command -v cargo-pgrx >/dev/null && cargo pgrx --version | grep -q " $pgrx\$" \
      || run_logged cargo install cargo-pgrx --version "$pgrx" --locked
    run_logged cargo pgrx init "--pg$PG_MAJOR=$PGC"
    ( cd "$src" && run_logged cargo pgrx install --pg-config "$PGC" --release \
      --no-default-features --features "pg$PG_MAJOR" ) ;;
esac

echo "== collect + relocate into $OUT =="
rm -rf "$OUT"; mkdir -p "$OUT/lib" "$OUT/share/extension"
# An extra's files: what its build added to the prefix beyond the core install.
ADDED=()
if [ -n "$ONLY" ]; then
  while IFS= read -r f; do ADDED+=("${f#./}"); done < <(
    comm -13 "$BASE_LIST" <( cd "$PREFIX" && find . \( -type f -o -type l \) | sort ))
  [ "${#ADDED[@]}" -gt 0 ] || { echo "FAIL: the $ONLY build added nothing to $PREFIX"; exit 1; }
fi
rpaths() { otool -l "$1" | awk '/cmd LC_RPATH/ {getline; getline; print $2}'; }
# The libraries a Mach-O file loads. Not `otool -L`: for a dylib that lists the file's own install
# name (LC_ID_DYLIB) first, and pg_analytics (a pgrx cdylib, so an MH_DYLIB) carried its builder
# path there; rewriting it with -change never took, so the vendoring loop below re-ran until the
# 6-hour job limit (dry run 46744098356, extra pg_analytics darwin: cancelled
# after 23466 re-signings of pg_analytics.dylib).
dylib_deps() {
  otool -l "$1" | awk '/cmd LC_(LOAD|LOAD_WEAK|REEXPORT|LAZY_LOAD|LOAD_UPWARD)_DYLIB$/ {getline; getline; print $2}'
}
relocate() {  # make a lib self-contained: @loader_path (macOS) / $ORIGIN (linux) for sibling deps
  local f="$1"
  if [ "$OS" = darwin ]; then
    # Drop the run paths the build left pointing into its own tree; keep only @loader_path.
    for rp in $(rpaths "$f"); do
      [ "$rp" = "@loader_path" ] || install_name_tool -delete_rpath "$rp" "$f"
    done
    rpaths "$f" | grep -qx "@loader_path" || install_name_tool -add_rpath "@loader_path" "$f"
    # A module built as a dylib (pg_analytics) names itself by its builder path: name it @rpath.
    if otool -l "$f" | awk '/cmd LC_ID_DYLIB$/ {id=1} END {exit !id}'; then
      install_name_tool -id "@rpath/$(basename "$f")" "$f"
    fi
    codesign -f -s - "$f"
  else
    patchelf --set-rpath '$ORIGIN' "$f" 2>/dev/null || true
  fi
}
# manifest rows: name key redistribution "runtime_deps..."
declare -a CORE_MEMBERS=(
  "file_fdw|file_fdw|bundled|"
  "postgres_fdw|postgres_fdw|bundled|"
  "fuzzystrmatch|fuzzystrmatch|bundled|"
  "sqlite_fdw|sqlite_fdw|bundled|libsqlite3 (system)"
  "mysql_fdw|mysql_fdw|bundled|libmysqlclient (bundled MariaDB Connector/C)"
  "pg_duckdb|pg_duckdb|bundled|libduckdb; aws-sdk-cpp/avro-c/roaring (static)"
  "libduckdb|libduckdb|bundled|"
  "pg_clickhouse|pg_clickhouse|bundled|libssl/libcrypto; liblz4; libzstd; libcurl; libuuid"
  "plpython3|plpython3u|bundled|libpython3.12 (the Provisa interpreter's, linked at staging)"
)
declare -a MEMBERS=()
PKGREL="${PKGLIB#"$PREFIX"/}"; EXTREL="${EXTDIR#"$PREFIX"/}"
if [ -z "$ONLY" ]; then
  MEMBERS=("${CORE_MEMBERS[@]}")
else
  for f in "${ADDED[@]}"; do
    case "$f" in
      "$PKGREL"/*."$SUF") n="$(basename "$f" ".$SUF")"; MEMBERS+=("$n|$n|bundled|$ONLY") ;;
      "$EXTREL"/*) cp "$PREFIX/$f" "$OUT/share/extension/" ;;
    esac
  done
  [ "${#MEMBERS[@]}" -gt 0 ] || { echo "FAIL: the $ONLY build installed no module into $PKGLIB"; exit 1; }
fi
manifest="$OUT/manifest.json"
extra_field=""; [ -z "$ONLY" ] || extra_field='"extra":"'$ONLY'",'
echo '{"os":"'$OS'","arch":"'$ARCH'","pg_major":"'$PG_MAJOR'",'"$extra_field"'"artifacts":[' > "$manifest"
first=1
for row in "${MEMBERS[@]}"; do
  IFS='|' read -r name key redis deps <<<"$row"
  src="$PKGLIB/$name.$SUF"; [ -e "$src" ] || { echo "  (missing $name.$SUF — skip)"; continue; }
  cp "$src" "$OUT/lib/"; relocate "$OUT/lib/$name.$SUF"
  if [ -z "$ONLY" ]; then
    [ -e "$EXTDIR/$key.control" ] && cp "$EXTDIR/$key.control" "$OUT/share/extension/" || true
    for s in "$EXTDIR/$key"--*.sql; do [ -e "$s" ] && cp "$s" "$OUT/share/extension/"; done
  fi
  sha="$( (command -v sha256sum >/dev/null && sha256sum "$OUT/lib/$name.$SUF" || shasum -a256 "$OUT/lib/$name.$SUF") | awk '{print $1}')"
  [ $first -eq 1 ] || echo ',' >> "$manifest"; first=0
  printf '  {"name":"%s","key":"%s","file":"lib/%s.%s","sha256":"%s","redistribution":"%s","runtime_deps":"%s"}' \
    "$name" "$key" "$name" "$SUF" "$sha" "$redis" "$deps" >> "$manifest"
done
add_row() {  # $1 file under $OUT, $2 name
  local sha; sha="$( (command -v sha256sum >/dev/null && sha256sum "$OUT/$1" || shasum -a256 "$OUT/$1") | awk '{print $1}')"
  [ $first -eq 1 ] || echo ',' >> "$manifest"; first=0
  printf '  {"name":"%s","key":"%s","file":"%s","sha256":"%s","redistribution":"bundled","runtime_deps":""}' \
    "$2" "$2" "$1" "$sha" >> "$manifest"
}
if [ -n "$ONLY" ]; then
  # Libraries the extra put beside PostgreSQL's own (pg_lake's libavro) ship with its modules;
  # pgduck_server and the DuckDB it links ship apart, in pgduck/, so that DuckDB never meets
  # pg_duckdb's libduckdb in the module directory.
  for f in "${ADDED[@]}"; do
    case "$f" in
      bin/*|lib/libduckdb*) dst=pgduck ;;
      lib/*/*|lib/*.a|lib/*.la) continue ;;
      lib/*) dst=lib ;;
      *) continue ;;
    esac
    mkdir -p "$OUT/$dst"; n="$(basename "$f")"
    cp -L "$PREFIX/$f" "$OUT/$dst/$n"; chmod u+w "$OUT/$dst/$n"
    if [ "$OS" = darwin ]; then
      case "$n" in *.dylib) install_name_tool -id "@rpath/$n" "$OUT/$dst/$n" ;; esac
      for rp in $(rpaths "$OUT/$dst/$n"); do
        [ "$rp" = "@loader_path" ] || install_name_tool -delete_rpath "$rp" "$OUT/$dst/$n"
      done
      rpaths "$OUT/$dst/$n" | grep -qx "@loader_path" || install_name_tool -add_rpath "@loader_path" "$OUT/$dst/$n"
      for d in $(dylib_deps "$OUT/$dst/$n"); do
        case "$d" in "$PREFIX"/lib/*) install_name_tool -change "$d" "@rpath/$(basename "$d")" "$OUT/$dst/$n" ;; esac
      done
      codesign -f -s - "$OUT/$dst/$n"
    else
      patchelf --set-rpath '$ORIGIN' "$OUT/$dst/$n"
    fi
    add_row "$dst/$n" "${n%%.*}"
  done
fi
if [ -e "$OUT/lib/plpython3.$SUF" ]; then
  # plpython3 loads libpython by name from beside itself (@rpath + @loader_path / $ORIGIN); staging
  # puts the running interpreter's libpython there. The build interpreter's path never ships.
  if [ "$OS" = darwin ]; then
    old="$(otool -L "$OUT/lib/plpython3.dylib" | awk '/libpython3/ {print $1}')"
    install_name_tool -change "$old" "@rpath/libpython3.12.dylib" "$OUT/lib/plpython3.dylib"
    codesign -f -s - "$OUT/lib/plpython3.dylib"
  else
    patchelf --set-rpath '$ORIGIN' "$OUT/lib/plpython3.so"
  fi
fi
if [ -e "$OUT/lib/postgres_fdw.$SUF" ]; then
  # postgres_fdw links the libpq this build made under $PREFIX: on macOS by that absolute path, on
  # Linux by soname, and neither exists on the machine that stages the bundle. Ship it beside the
  # modules, under a name the stager's *.$SUF glob copies, and point postgres_fdw at that copy.
  if [ "$OS" = darwin ]; then
    cp "$PREFIX/lib/libpq.5.dylib" "$OUT/lib/libpq.dylib"
    install_name_tool -id "@rpath/libpq.dylib" "$OUT/lib/libpq.dylib"
    old="$(otool -L "$OUT/lib/postgres_fdw.dylib" | awk '/libpq/ {print $1}')"
    install_name_tool -change "$old" "@rpath/libpq.dylib" "$OUT/lib/postgres_fdw.dylib"
    codesign -f -s - "$OUT/lib/libpq.dylib" "$OUT/lib/postgres_fdw.dylib"
  else
    cp -L "$PREFIX/lib/libpq.so.5" "$OUT/lib/libpq.so"
    patchelf --set-soname libpq.so "$OUT/lib/libpq.so"
    patchelf --set-rpath '$ORIGIN' "$OUT/lib/libpq.so"  # its build-tree run path means nothing here
    patchelf --replace-needed libpq.so.5 libpq.so "$OUT/lib/postgres_fdw.so"
  fi
  sha="$( (command -v sha256sum >/dev/null && sha256sum "$OUT/lib/libpq.$SUF" || shasum -a256 "$OUT/lib/libpq.$SUF") | awk '{print $1}')"
  echo ',' >> "$manifest"
  printf '  {"name":"libpq","key":"libpq","file":"lib/libpq.%s","sha256":"%s","redistribution":"bundled","runtime_deps":""}' \
    "$SUF" "$sha" >> "$manifest"
fi
if [ -e "$OUT/lib/mysql_fdw.$SUF" ]; then
  # mysql_fdw dlopens the client by the name its Makefile derived from the client's link flags
  # (libmysqlclient.<suf> for Connector/C's -lmariadb); the dlopen finds it beside the module
  # (the pkglibdir on macOS, mysql_fdw's $ORIGIN run path on Linux).
  if [ "$OS" = darwin ]; then
    cp -L "$MCC_PREFIX/lib/mariadb/libmariadb.3.dylib" "$OUT/lib/libmysqlclient.dylib"
    install_name_tool -id "@rpath/libmysqlclient.dylib" "$OUT/lib/libmysqlclient.dylib"
    relocate "$OUT/lib/libmysqlclient.dylib"
  else
    cp -L "$MCC_PREFIX/lib/mariadb/libmariadb.so.3" "$OUT/lib/libmysqlclient.so"
    patchelf --set-soname libmysqlclient.so "$OUT/lib/libmysqlclient.so"
    patchelf --set-rpath '$ORIGIN' "$OUT/lib/libmysqlclient.so"
  fi
  sha="$( (command -v sha256sum >/dev/null && sha256sum "$OUT/lib/libmysqlclient.$SUF" || shasum -a256 "$OUT/lib/libmysqlclient.$SUF") | awk '{print $1}')"
  echo ',' >> "$manifest"
  printf '  {"name":"libmysqlclient","key":"libmysqlclient","file":"lib/libmysqlclient.%s","sha256":"%s","redistribution":"bundled (MariaDB Connector/C, LGPL-2.1)","runtime_deps":""}' \
    "$SUF" "$sha" >> "$manifest"
fi
if [ "$OS" = darwin ]; then
  # A module may load only the OS's own libraries (/usr/lib, /System) and the bundle's. Anything
  # else it links by absolute path (Homebrew's libssl/libcrypto/lz4/zstd for pg_clickhouse) ships
  # beside it and loads through @rpath + @loader_path; repeat until the vendored libraries' own
  # dependencies are covered too.
  #
  # A vendored library's own @rpath references resolve against the run paths of the file it was
  # copied from (Homebrew's libbrotlidec loads @rpath/libbrotlicommon.1.dylib through
  # @loader_path/../lib): resolve them there before those run paths are dropped, and ship the
  # target beside it. Dry run 46744098356: "libbrotlidec.1.dylib loads
  # @rpath/libbrotlicommon.1.dylib, which the bundle does not ship".
  VSRC="$(mktemp -d)"  # VSRC/<copied name> holds the path it was copied from
  vendor() {  # vendor <source path> <dest dir>: copy a non-OS library into the bundle
    local src="$1" dir="$2" name rel sha rp
    name="$(basename "$src")"; rel="${dir#"$OUT"/}"
    [ -e "$dir/$name" ] && return 0
    cp -L "$src" "$dir/$name"; chmod 755 "$dir/$name"
    readlink -f "$src" > "$VSRC/$name"
    # Homebrew's libcurl loads Homebrew's Brotli: the copy a bundle ships is the fixed one.
    case "$name" in libbrotli*)
      require_fixed_brotli "$src" "$(otool -L "$src" | sed -n '2s/.*current version \([0-9.]*\)).*/\1/p')" ;;
    esac
    install_name_tool -id "@rpath/$name" "$dir/$name"
    for rp in $(rpaths "$dir/$name"); do  # its own install's run paths mean nothing here
      [ "$rp" = "@loader_path" ] || install_name_tool -delete_rpath "$rp" "$dir/$name"
    done
    rpaths "$dir/$name" | grep -qx "@loader_path" \
      || install_name_tool -add_rpath "@loader_path" "$dir/$name"
    codesign -f -s - "$dir/$name"
    sha="$(shasum -a256 "$dir/$name" | awk '{print $1}')"
    echo ',' >> "$manifest"
    printf '  {"name":"%s","key":"%s","file":"%s/%s","sha256":"%s","redistribution":"bundled","runtime_deps":""}' \
      "${name%%.*}" "${name%%.*}" "$rel" "$name" "$sha" >> "$manifest"
    changed=1
  }
  rpath_source() {  # rpath_source <original file> <@rpath/name>: the file it resolves to there
    local orig="$1" name="${2#@rpath/}" rp
    for rp in $(rpaths "$orig"); do
      rp="${rp/#@loader_path/$(dirname "$orig")}"
      [ -e "$rp/$name" ] && { echo "$rp/$name"; return 0; }
    done
    return 1
  }
  changed=1
  while [ "$changed" = 1 ]; do
    changed=0
    for f in "$OUT"/lib/*.dylib "$OUT"/pgduck/*; do
      [ -e "$f" ] || continue
      dir="$(dirname "$f")"
      for d in $(dylib_deps "$f"); do
        case "$d" in
          /usr/lib/*|/System/*|@loader_path/*) continue ;;
          @rpath/*)
            # Only a vendored library's references resolve against its source; the bundle's
            # own modules' @rpath references are checked by the verify step below.
            if [ ! -e "$dir/${d#@rpath/}" ] && [ -e "$VSRC/$(basename "$f")" ] \
              && src="$(rpath_source "$(cat "$VSRC/$(basename "$f")")" "$d")"; then
              vendor "$src" "$dir"
            fi
            continue ;;
        esac
        vendor "$d" "$dir"
        install_name_tool -change "$d" "@rpath/$(basename "$d")" "$f"
        rpaths "$f" | grep -qx "@loader_path" || install_name_tool -add_rpath "@loader_path" "$f"
        codesign -f -s - "$f"
        changed=1
      done
    done
  done
fi
echo '' >> "$manifest"; echo ']}' >> "$manifest"

echo "== strip: each binary keeps only what the loader reads =="
# The symbol tables and debug info are for a debugger, not the loader: dynamic symbols (_PG_init,
# Pg_magic_func, libduckdb's API) stay. Unstripped, linux-x64's two majors made a 101.3 MB wheel,
# over PyPI's 100 MB per-file limit (dry run 47962297710); stripped, 90.6 MB. A Mach-O file is
# re-signed after: arm64 macOS refuses to load one whose ad-hoc signature no longer matches.
strip_binaries() {  # strip_binaries <dir>...: every ELF and Mach-O file under each dir
  local f
  while IFS= read -r -d '' f; do
    case "$(file -b "$f")" in
      ELF*) strip --strip-unneeded "$f" ;;
      Mach-O*) strip -x "$f"; codesign -f -s - "$f" ;;
    esac
  done < <(find "$@" -type f -print0)
}
for d in "$OUT/lib" "$OUT/pgduck"; do
  [ ! -d "$d" ] || strip_binaries "$d"
done

echo "== verify: the bundle loads only the OS's libraries and its own =="
for f in "$OUT"/lib/*."$SUF" "$OUT"/pgduck/*; do
  [ -e "$f" ] || continue
  if [ "$OS" = darwin ]; then
    for d in $(dylib_deps "$f"); do
      case "$d" in
        /usr/lib/*|/System/*) ;;
        @rpath/libpython3.12.dylib) ;;  # linked at staging: the running interpreter's
        @rpath/*|@loader_path/*)
          [ -e "$(dirname "$f")/$(basename "$d")" ] \
            || { echo "FAIL: $(basename "$f") loads $d, which the bundle does not ship"; exit 1; } ;;
        *) echo "FAIL: $(basename "$f") loads $d (not the OS's, not the bundle's)"; exit 1 ;;
      esac
    done
    for rp in $(rpaths "$f"); do
      [ "$rp" = "@loader_path" ] || { echo "FAIL: $(basename "$f") has run path $rp"; exit 1; }
    done
  fi
  if [ "$OS" = darwin ]; then deps="$(dylib_deps "$f") $(rpaths "$f")"
  else deps="$(patchelf --print-needed "$f") $(patchelf --print-rpath "$f" | tr ':' ' ')"; fi
  for d in $deps; do
    # Library references and run paths both: neither may name the build tree or a home directory.
    case "$d" in
      "$CACHE"/*|"$PREFIX"/*|"$ROOT"/*|/Users/*|/home/*|/tmp/*|/private/*)
        echo "FAIL: $(basename "$f") references $d (builder path)"; exit 1 ;;
    esac
    # A Linux soname this build produced must ship in the bundle.
    if [ "$OS" = linux ] && [ -e "$PREFIX/lib/$d" ] && [ ! -e "$(dirname "$f")/$d" ]; then
      echo "FAIL: $(basename "$f") needs $d, which this build made and the bundle does not ship"; exit 1
    fi
  done
done

echo "== merge the extras built for this bundle (EXTRA_TREES) =="
# Each <EXTRA_TREES>/<name>/ is one extra's tree (PG_EXT_ONLY), already relocated and smoke-tested
# by its own job; its files join the bundle beside the core members, and its rows join the manifest.
[ -z "$ONLY" ] || [ -z "${EXTRA_TREES:-}" ] || { echo "FAIL: EXTRA_TREES is for a bundle build"; exit 1; }
python3 - "$OUT" "${EXTRA_TREES:-}" <<'PY'
import filecmp, json, pathlib, shutil, sys
out, trees = pathlib.Path(sys.argv[1]), sys.argv[2]
manifest = json.loads((out / "manifest.json").read_text())
for tree in sorted(pathlib.Path(trees).glob("*/manifest.json")) if trees else []:
    extra = json.loads(tree.read_text())
    plat = {k: extra[k] for k in ("os", "arch", "pg_major")}
    if plat != {k: manifest[k] for k in plat}:
        sys.exit(f"FAIL: {tree.parent.name} was built for {plat}, not this bundle")
    for f in tree.parent.rglob("*"):
        rel = f.relative_to(tree.parent)
        if f.is_dir() or rel.name == "manifest.json":
            continue
        dst = out / rel
        if dst.exists() and not filecmp.cmp(f, dst, shallow=False):
            sys.exit(f"FAIL: {extra['extra']} ships {rel}, which the bundle already holds, different")
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(f, dst)
    manifest["artifacts"] += extra["artifacts"]
    manifest.setdefault("extras", []).append(extra["extra"])
    print(f"  merged {extra['extra']} ({len(extra['artifacts'])} files)")
(out / "manifest.json").write_text(json.dumps(manifest, indent=1) + "\n")
PY

echo "== manifest checksums: of the files as they ship =="
# Relocation (install_name_tool, patchelf, codesign) rewrites a module after its row was written,
# so every checksum is taken again here, from the final file, and the manifest is valid JSON.
python3 - "$OUT" <<'PY'
import hashlib, json, pathlib, sys
out = pathlib.Path(sys.argv[1])
manifest = json.loads((out / "manifest.json").read_text())
for artifact in manifest["artifacts"]:
    artifact["sha256"] = hashlib.sha256((out / artifact["file"]).read_bytes()).hexdigest()
(out / "manifest.json").write_text(json.dumps(manifest, indent=1) + "\n")
PY

echo "== package =="
if [ -n "$ONLY" ]; then
  TARBALL="${TARBALL:-$ROOT/dist/provisa-pg-ext-$ONLY-$BUNDLE.tar.gz}"
else
  TARBALL="${TARBALL:-$ROOT/dist/provisa-pg-ext-$BUNDLE.tar.gz}"
fi
tar -czf "$TARBALL" -C "$OUT" .
( cd "$(dirname "$TARBALL")" && { command -v sha256sum >/dev/null && sha256sum "$(basename "$TARBALL")" || shasum -a256 "$(basename "$TARBALL")"; } > "$TARBALL.sha256" )
echo "BUNDLE: $TARBALL"; cat "$manifest"
