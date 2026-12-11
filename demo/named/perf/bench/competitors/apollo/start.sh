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
# `prisma db pull`, add the bench's two relations (relate.mjs), generate the Prisma client, serve.
# The tables must exist first, as for PostGraphile. Any step that fails stops the container.
set -eu
cp schema.base.prisma schema.prisma
node_modules/.bin/prisma db pull
node relate.mjs schema.prisma
node_modules/.bin/prisma generate
exec node server.mjs
