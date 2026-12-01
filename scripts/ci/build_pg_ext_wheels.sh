#!/usr/bin/env bash
# Copyright (c) 2026 Kenneth Stott
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# Build provisa-pg-ext's wheels: one per platform that has a bundle under <bundles-root>, tagged for
# that platform and holding every PostgreSQL major's bundle built for it
# (packaging/pg-ext/collect.py). All platforms in one wheel pass PyPI's 100 MB per-file limit.
#
# Usage: build_pg_ext_wheels.sh <bundles-root> <out-dir>
#   <bundles-root>/<bundle>/  an extracted provisa-pg-ext-<bundle>.tar.gz
set -euo pipefail

root=$1
out=$2
collect=packaging/pg-ext/collect.py
# setuptools reuses build/ and *.egg-info between builds; the checkout keeps none of it.
trap 'rm -rf packaging/pg-ext/build packaging/pg-ext/*.egg-info packaging/pg-ext/provisa_pg_ext/_ext wheel-build' EXIT

mkdir -p "$out"
built=0
for platform in $(python "$collect" platforms "$root"); do
  python "$collect" "$root" "$platform"
  rm -rf packaging/pg-ext/build packaging/pg-ext/*.egg-info "wheel-build/$platform"
  python -m build --wheel --outdir "wheel-build/$platform" packaging/pg-ext
  python -m wheel tags --remove --platform-tag "$(python "$collect" wheel-tag "$platform")" \
    "wheel-build/$platform"/provisa_pg_ext-*-py3-none-any.whl
  mv "wheel-build/$platform"/*.whl "$out"/
  built=$((built + 1))
done
[ "$built" -gt 0 ] || { echo "[wheels] no bundle under $root"; exit 1; }
ls -l "$out"
