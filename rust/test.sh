#!/bin/bash
# The Rust crates' own tests (cargo test), for every crate of the workspace (rust/encoders, REQ-2445),
# or for the crates named (Cargo package names, as `cargo test -p` takes them):
#   rust/test.sh [crate ...]
# Every crate is tested on the workspace's one lock, with the Python modules on, as the wheels are
# built. The vendored chrono-tz is tested as upstream tests it (its lib, with serde); the other
# vendored crates (chrono-tz-build, ryu-pg) run no tests here.
# The crates are Python extensions (pyo3's extension-module), which leaves libpython unlinked; the
# test binaries link PYO3_PYTHON's (the venv's python unless it is set).
# In CI (CI=true) a warning fails the run: the compiler's in any crate built from this tree, and
# cargo's own about their manifests. A local run prints them.
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
export PYO3_PYTHON="${PYO3_PYTHON:-$root/.venv/bin/python}"
libdir="$("$PYO3_PYTHON" -c "import sysconfig; print(sysconfig.get_config_var('LIBDIR'))")"
version="$("$PYO3_PYTHON" -c "import sysconfig; print(sysconfig.get_config_var('LDVERSION'))")"
export RUSTFLAGS="-L $libdir -l python$version"
[ "${CI:-}" != true ] || RUSTFLAGS="$RUSTFLAGS -D warnings"
export DYLD_LIBRARY_PATH="$libdir" LD_LIBRARY_PATH="$libdir"
export CARGO_TARGET_DIR="${CARGO_TARGET_DIR:-$root/rust/encoders/target/tests}"
cd "$root/rust/encoders"
failed=()
if [ "${CI:-}" = true ]; then
  echo "== manifests"
  said="$(cargo metadata --locked --no-deps --format-version 1 2>&1 >/dev/null)" || failed+=(manifests)
  echo "$said" >&2
  ! grep -q '^warning' <<<"$said" || failed+=(manifests)
fi
if [ "$#" -eq 0 ]; then
  echo "== workspace"
  cargo test --locked --workspace --no-fail-fast --exclude chrono-tz --exclude chrono-tz-build --exclude ryu-pg || failed+=(workspace)
  # The module as it ships: cargo test compiles _encoders itself only as a test.
  echo "== module"
  cargo build --locked --lib || failed+=(module)
  set -- chrono-tz
fi
for crate in "$@"; do
  echo "== $crate"
  features=()
  # Upstream's serde tests are behind its serde feature; the other is the one the encoders build with.
  [ "$crate" != chrono-tz ] || features=(--lib --features serde,filter-by-regex)
  cargo test --locked -p "$crate" --no-fail-fast ${features[@]+"${features[@]}"} || failed+=("$crate")
done
[ "${#failed[@]}" -eq 0 ] || { echo "rust tests failed in: ${failed[*]}" >&2; exit 1; }
