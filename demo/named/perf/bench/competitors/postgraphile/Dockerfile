# Copyright (c) 2026 Kenneth Stott
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
#
# PostGraphile v5 for the perf bench's competitor comparison (REQ-2396). PostGraphile publishes no
# v5 server image, so this one installs the exact versions package-lock.json pins on a pinned Node.
FROM node:22.24.0-alpine
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci --omit=dev --ignore-scripts
COPY graphile.config.mjs postgraphile.tags.json5 switches.mjs otel.mjs server.mjs pm2.config.cjs start.sh ./
ENV NODE_ENV=production
EXPOSE 5678
CMD ["./start.sh"]
