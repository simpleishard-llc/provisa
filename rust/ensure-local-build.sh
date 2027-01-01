#!/bin/bash
# Builds provisa._encoders with rust/build-local.sh when the module Python would import is missing or
# older than any Rust source under rust/ (a Cargo.toml, Cargo.lock, build.rs,
# rust/.cargo/config.toml, or a file under a src/ or third_party/ directory), or the built-in
# connectors' worker beside it (provisa/provisa-connectors, REQ-2267) is; otherwise builds nothing.
# The start scripts that run the API from a source checkout call it before the API starts:
# pgwire, gRPC and JSON encode through the module, with no Python fallback, so a missing cargo or a
# failed build stops the start.
#
# provisa/ can hold two builds: _encoders.so (rust/build-local.sh) and one under a name the
# interpreter tries first, such as _encoders.cpython-312-darwin.so (`uv sync` building provisa).
# The first name in the interpreter's own order is the module it imports, so a build there older
# than the sources is removed: it would hide every later build. A build under a name this
# interpreter never tries (another platform's, in a shared checkout) is left alone.
#   rust/ensure-local-build.sh
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
so="$root/provisa/_encoders.so"
program="$root/provisa/provisa-connectors"
python="$root/.venv/bin/python"

# The first Rust source newer than the module $1, or nothing.
newer_source() {
  find "$root/rust" -name target -prune -o -type f \
    \( -name Cargo.toml -o -name Cargo.lock -o -name build.rs -o -path '*/.cargo/config.toml' \
       -o -path '*/src/*' -o -path '*/third_party/*' \) -newer "$1" -print -quit
}

if [ ! -x "$python" ]; then
  echo "ERROR: $python not found. Which build of provisa._encoders a start imports" >&2
  echo "       depends on that interpreter. Create the environment (./venv.sh) and start again." >&2
  exit 1
fi
suffixes="$("$python" -c 'import importlib.machinery as m; print(*m.EXTENSION_SUFFIXES, sep="\n")')"

reason="provisa._encoders is not built ($so is missing): building it (rust/build-local.sh)"
for suffix in $suffixes; do
  module="$root/provisa/_encoders$suffix"
  [ -f "$module" ] || continue
  newer="$(newer_source "$module")"
  if [ -z "$newer" ]; then
    if [ ! -f "$program" ]; then
      reason="the connectors' worker is not built ($program is missing): building it (rust/build-local.sh)"
      break
    fi
    newer="$(newer_source "$program")"
    [ -z "$newer" ] && exit 0
    reason="$program is older than $newer: rebuilding it (rust/build-local.sh)"
    break
  fi
  if [ "$module" = "$so" ]; then
    reason="provisa._encoders is older than $newer: rebuilding it (rust/build-local.sh)"
  else
    rm -f "$module"
    echo "Removed $module: a build of provisa._encoders older than $newer, which Python imports ahead of $so"
  fi
done
echo "$reason"

if ! command -v cargo >/dev/null 2>&1; then
  echo "ERROR: cargo not found. provisa._encoders (the Rust encoders pgwire, gRPC and JSON use)" >&2
  echo "       must be built from rust/ to run from source. Install Rust (https://rustup.rs or" >&2
  echo "       'brew install rust') and start again." >&2
  exit 1
fi
if ! "$root/rust/build-local.sh"; then
  echo "ERROR: building provisa._encoders failed (rust/build-local.sh, output above);" >&2
  echo "       $so was not built. Fix the build and start again." >&2
  exit 1
fi
