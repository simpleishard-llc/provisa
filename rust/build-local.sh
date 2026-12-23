#!/bin/bash
# Builds provisa._encoders (rust/encoders, with rust/pgwire linked in) for this machine and copies
# the module to <out dir>/_encoders.so (default: provisa/, where an editable install puts it; git
# ignores it there). A scratch <out dir> keeps the build out of the tree: link
# provisa/_encoders.so to it. Nothing is installed into any venv. A build in <out dir> under a name
# the interpreter tries before _encoders.so (`uv sync` leaves one) is removed, so the module just
# built is the one Python imports.
#   rust/build-local.sh [out dir]        NATIVE=1 tunes the build for this CPU (benchmarks only;
#                                        the shipped wheels are built without target-cpu).
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
out="${1:-$root/provisa}"
cd "$root/rust/encoders"
if [ "${NATIVE:-0}" = 1 ]; then
  # RUSTFLAGS replaces rust/.cargo/config.toml's flags, so it carries the link arguments too.
  export RUSTFLAGS="-C link-arg=-undefined -C link-arg=dynamic_lookup -C target-cpu=native"
fi
export PYO3_PYTHON="${PYO3_PYTHON:-$root/.venv/bin/python}"
suffixes="$("$PYO3_PYTHON" -c 'import importlib.machinery as m; print(*m.EXTENSION_SUFFIXES, sep="\n")')"
cargo build --release --lib
mkdir -p "$out"
for lib in target/release/lib_encoders.dylib target/release/lib_encoders.so; do
  [ -f "$lib" ] || continue
  # A new file renamed over the module, never a copy onto it: macOS keeps the code signature it
  # checked for a file, so the next process that maps a module rewritten in place is killed
  # (SIGKILL, Code Signature Invalid).
  staged="$(mktemp "$out/._encoders.so.XXXXXX")"
  trap 'rm -f "$staged"' EXIT
  cp "$lib" "$staged"
  chmod 755 "$staged"
  mv -f "$staged" "$out/_encoders.so"
  for suffix in $suffixes; do
    hiding="$out/_encoders$suffix"
    if [ "$suffix" != .so ] && [ -f "$hiding" ]; then
      rm -f "$hiding"
      echo "Removed $hiding: another build of provisa._encoders, which Python imports ahead of $out/_encoders.so"
    fi
  done
  exit 0
done
echo "no lib_encoders built" >&2
exit 1
