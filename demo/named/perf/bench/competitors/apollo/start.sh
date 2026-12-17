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
# switches.mjs). The server runs under PM2 in cluster mode (REQ-2396, amended 2026-12-15
# 81c82cd1a7): pm2-runtime with pm2.config.cjs, its instances (-i) the logical CPUs of the container's cpuset
# (nproc reads the affinity mask), the instances sharing one port, after the client is generated
# once; an instance that exits is not started again. Each instance's pool is BENCH_POOL_MAX
# connections (server.mjs), which the bench sets so the instances together hold the pool the other
# products hold.
set -eu
: "${BENCH_POOL_MAX:?BENCH_POOL_MAX is not set: each instance's pool is the bench's to size}"
cp schema.base.prisma schema.prisma
node_modules/.bin/prisma db pull
node relate.mjs schema.prisma "$BENCH_DATASETS"
node_modules/.bin/prisma generate
case "${BENCH_OTEL:-off}" in
  on) BENCH_NODE_ARGS="--import ./otel.mjs" ;;
  off) BENCH_NODE_ARGS="" ;;
  *) echo "BENCH_OTEL is \"$BENCH_OTEL\": expected on or off" >&2; exit 2 ;;
esac
BENCH_INSTANCES=$(nproc)
export BENCH_INSTANCES BENCH_NODE_ARGS
echo "PM2 cluster mode: $BENCH_INSTANCES instances, pool $BENCH_POOL_MAX each"
# The count is pm2.config.cjs's "instances", the setting -i gives on the command line: PM2 takes a
# file's count from the file, and pm2-runtime 7.1.4 hands a -i given beside a file to the app as its
# arguments (the fourth smoke: "Unknown arguments: i, start, pm2.config.cjs").
exec node_modules/.bin/pm2-runtime start pm2.config.cjs
