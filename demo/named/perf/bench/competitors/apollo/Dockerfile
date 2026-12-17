# Copyright (c) 2026 Kenneth Stott
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
#
# Apollo Server 5 with resolvers over Prisma for the perf bench's competitor comparison (REQ-2396):
# the exact versions package-lock.json pins on a pinned Node. The install runs Prisma's postinstall,
# which fetches the schema engine `prisma db pull` uses for this platform.
FROM node:22.24.0-alpine
WORKDIR /app
ENV CHECKPOINT_DISABLE=1 PRISMA_HIDE_UPDATE_MESSAGE=1
COPY package.json package-lock.json ./
RUN npm ci
COPY prisma.config.mjs schema.base.prisma schema.graphql relate.mjs switches.mjs otel.mjs server.mjs pm2.config.cjs start.sh ./
ENV NODE_ENV=production
EXPOSE 4000
CMD ["./start.sh"]
