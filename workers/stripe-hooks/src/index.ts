// Copyright (c) 2026 Kenneth Stott
// Canary: 7481d0b2-9e51-432a-9317-281de39581c3
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// hooks.provisa.dev: Stripe webhook receiver and forwarder. See README.md for the flow and
// what must be set before it takes traffic.

import { type Clock, consume } from './consume';
import type { Env, QueuedEvent } from './env';
import { receive } from './receive';

const runtimeClock: Clock = {
  now: () => Date.now(),
  sleep: (ms) => scheduler.wait(ms),
};

export default {
  fetch(request: Request, env: Env): Promise<Response> {
    return receive(request, env);
  },
  queue(batch: MessageBatch<QueuedEvent>, env: Env): Promise<void> {
    return consume(batch, env, runtimeClock);
  },
} satisfies ExportedHandler<Env, QueuedEvent>;
