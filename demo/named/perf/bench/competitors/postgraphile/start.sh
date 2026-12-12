#!/bin/sh
# Copyright (c) 2026 Kenneth Stott
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
#
# PostGraphile at container start: with OpenTelemetry (otel.mjs) when BENCH_OTEL is on (REQ-2403;
# unset is off, as in switches.mjs), plain otherwise.
set -eu
case "${BENCH_OTEL:-off}" in
  on) exec node --import ./otel.mjs node_modules/.bin/postgraphile -C graphile.config.mjs ;;
  off) exec node node_modules/.bin/postgraphile -C graphile.config.mjs ;;
  *) echo "BENCH_OTEL is \"$BENCH_OTEL\": expected on or off" >&2; exit 2 ;;
esac
