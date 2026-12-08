#!/usr/bin/env bash
# Copyright (c) 2026 Kenneth Stott
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# Build the pg-ext wheels: one per platform per PostgreSQL major with a bundle under <bundles-root>
# (REQ-898, amended 2026-12-07). PostgreSQL 16 (pgserver's) is provisa-pg-ext; each other major is
# its own project, provisa-pg-ext-pg<major> (packaging/pg-ext/collect.py). Each wheel is tagged for
# its platform; the workflow's next step (collect.py check-wheels) refuses any of 100 MB or more.
#
# Usage: build_pg_ext_wheels.sh <bundles-root> <out-dir>
#   <bundles-root>/<bundle>/  an extracted provisa-pg-ext-<bundle>.tar.gz
set -euo pipefail

root=$1
out=$2
collect=packaging/pg-ext/collect.py
# Each wheel is built from its own staged project under wheel-build/; the checkout keeps none of it.
trap 'rm -rf wheel-build' EXIT

mkdir -p "$out"
built=0
for platform in $(python "$collect" platforms "$root"); do
  tag=$(python "$collect" wheel-tag "$platform")
  for major in $(python "$collect" majors "$root" "$platform"); do
    work="wheel-build/$platform-pg$major"
    python "$collect" stage "$root" "$platform" "$major" "$work/project"
    python -m build --wheel --outdir "$work/dist" "$work/project"
    python -m wheel tags --remove --platform-tag "$tag" "$work"/dist/*-py3-none-any.whl
    mv "$work"/dist/*.whl "$out"/
    built=$((built + 1))
  done
done
[ "$built" -gt 0 ] || { echo "[wheels] no bundle under $root"; exit 1; }
ls -l "$out"
