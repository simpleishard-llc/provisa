// Copyright (c) 2026 Kenneth Stott
// Canary: 6afb51f5-7b92-475e-9f14-d25a25ea573d
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { cloudflareTest } from '@cloudflare/vitest-plugin';
import { defineConfig } from 'vitest/config';

// Tests run inside workerd through Miniflare, with wrangler.jsonc's bindings and queues. The
// secrets below are test-only values generated for this suite; real ones are never in the repo.
export default defineConfig({
  plugins: [
    cloudflareTest({
      wrangler: { configPath: './wrangler.jsonc' },
      miniflare: {
        bindings: {
          STRIPE_WEBHOOK_SECRET_LIVE: 'whsec_unit_live',
          STRIPE_WEBHOOK_SECRET_TEST: 'whsec_unit_test',
          FORWARD_SIGNING_SECRET: 'whsec_unit_forward',
          FRONT_DOOR_STATUS_TOKEN: 'unit-status-token',
        },
      },
    }),
  ],
  test: { include: ['test/**/*.test.ts'] },
});
