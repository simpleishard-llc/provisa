#!/bin/bash
# The Rust crates' own tests (cargo test), for every crate under rust/, or for the ones named:
#   rust/test.sh [directory under rust/ ...]
# Each directory in CRATES holds the Cargo.lock its tests run on; encoders is the workspace of the
# compiled operations (rust/ops), tested with their Python modules on, as the wheels are built.
# The crates are Python extensions (pyo3's extension-module), which leaves libpython unlinked; the
# test binaries link PYO3_PYTHON's (the venv's python unless it is set).
set -euo pipefail
CRATES=(pgwire pgwire/third_party/chrono-tz encoders/grpc encoders/json encoders)
[ "$#" -eq 0 ] || CRATES=("$@")
root="$(cd "$(dirname "$0")/.." && pwd)"
export PYO3_PYTHON="${PYO3_PYTHON:-$root/.venv/bin/python}"
libdir="$("$PYO3_PYTHON" -c "import sysconfig; print(sysconfig.get_config_var('LIBDIR'))")"
version="$("$PYO3_PYTHON" -c "import sysconfig; print(sysconfig.get_config_var('LDVERSION'))")"
export RUSTFLAGS="-L $libdir -l python$version"
export DYLD_LIBRARY_PATH="$libdir" LD_LIBRARY_PATH="$libdir"
# One build of the crates they share.
export CARGO_TARGET_DIR="${CARGO_TARGET_DIR:-$root/rust/encoders/target/tests}"
failed=()
for crate in "${CRATES[@]}"; do
  echo "== rust/$crate"
  features=()
  # Upstream's serde tests are behind its serde feature; the other is the one the encoders build with.
  [ "$crate" != pgwire/third_party/chrono-tz ] || features=(--lib --features serde,filter-by-regex)
  (cd "$root/rust/$crate" && cargo test --locked --workspace --no-fail-fast ${features[@]+"${features[@]}"}) || failed+=("$crate")
done
[ "${#failed[@]}" -eq 0 ] || { echo "rust tests failed in: ${failed[*]}" >&2; exit 1; }
