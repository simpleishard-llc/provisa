#!/bin/bash
# The file times cargo judges a kept build folder by (.github/workflows/rust-build-cache.yml).
#   rust-sources.sh record    before a build that is kept: writes what each file under rust/ holds beside
#                             it and gives each one fixed, old time
#   rust-sources.sh restore   before a build on a kept one: gives that time to each file the kept build was
#                             made from, and a new one to every other
# Cargo rebuilds a crate when one of its files is newer than the build, and a checkout makes every
# file new. A commit's time would not do: a branch switched back to an older commit would bring a
# changed file older than the build, and a checkout of one commit knows no other's time. So the
# content decides. The time is the same in both, as cargo runs a build script that names no file
# again when the newest time in its crate is any other. Run at the top of a checkout.
set -euo pipefail
export LC_ALL=C
kept=rust/encoders/target/provisa-rust-sources
built=200001010000
case "${1:-}" in
  record)
    mkdir -p "$(dirname "$kept")"
    git ls-files -s rust | sort > "$kept"
    git ls-files -z rust | xargs -0 touch -t "$built"
    ;;
  restore)
    now="$(mktemp)"
    trap 'rm -f "$now"' EXIT
    git ls-files -s rust | sort > "$now"
    git ls-files -z rust | xargs -0 touch
    # A file that is gone has no time cargo could read: every file stays new.
    gone="$(comm -23 <(cut -f2 "$kept" | sort) <(cut -f2 "$now" | sort))"
    if [ -n "$gone" ]; then
      printf 'gone since the kept build, so every crate of ours is rebuilt:\n%s\n' "$gone"
      exit 0
    fi
    comm -12 "$kept" "$now" | cut -f2 | tr '\n' '\0' | xargs -0 touch -t "$built"
    echo "$(comm -12 "$kept" "$now" | wc -l | tr -d ' ') files under rust/ are as in the kept build; changed or new since:"
    comm -13 "$kept" "$now" | cut -f2
    ;;
  *)
    echo "usage: rust-sources.sh record|restore" >&2
    exit 2
    ;;
esac
