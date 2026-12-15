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
# Apollo Server + Prisma at container start (REQ-2396): introspect the bench database with
# `prisma db pull`, add the relations of the datasets the database was loaded with (BENCH_DATASETS,
# relate.mjs), generate the Prisma client, serve. The tables must exist first, as for PostGraphile.
# Any step that fails stops the container; an unset BENCH_DATASETS fails it (set -u). The server
# runs with OpenTelemetry (otel.mjs) when BENCH_OTEL is on (REQ-2403; unset is off, as in
# switches.mjs). The server runs as one process a CPU of the container's cpuset, by Node's cluster
# module (cluster.mjs; REQ-2396, every core it is given), after the client is generated once.
set -eu
cp schema.base.prisma schema.prisma
node_modules/.bin/prisma db pull
node relate.mjs schema.prisma "$BENCH_DATASETS"
node_modules/.bin/prisma generate
case "${BENCH_OTEL:-off}" in
  on) exec node cluster.mjs --import ./otel.mjs -- server.mjs ;;
  off) exec node cluster.mjs -- server.mjs ;;
  *) echo "BENCH_OTEL is \"$BENCH_OTEL\": expected on or off" >&2; exit 2 ;;
esac
