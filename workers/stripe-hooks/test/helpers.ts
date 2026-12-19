// Copyright (c) 2026 Kenneth Stott
// Canary: ac7fcf78-90d0-454c-9a8b-72825e4c0c45
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { env } from 'cloudflare:test';
import type { Clock } from '../src/consume';
import type { DeadLetter, Env, QueuedEvent } from '../src/env';

/** A queue that records what is sent to it. */
export class RecordingQueue<T> {
  sent: { body: T; options?: QueueSendOptions }[] = [];
  async send(body: T, options?: QueueSendOptions): Promise<void> {
    this.sent.push({ body, options });
  }
  async sendBatch(): Promise<void> {
    throw new Error('sendBatch is not used by stripe-hooks');
  }
}

/** The suite's env (wrangler.jsonc vars + test secrets) with recording queues in place of the real ones. */
export function testEnv(): { env: Env; events: RecordingQueue<QueuedEvent>; deadLetters: RecordingQueue<DeadLetter> } {
  const events = new RecordingQueue<QueuedEvent>();
  const deadLetters = new RecordingQueue<DeadLetter>();
  const merged = {
    ...env,
    STRIPE_EVENTS: events as unknown as Queue<QueuedEvent>,
    DEAD_LETTERS: deadLetters as unknown as Queue<DeadLetter>,
  } as Env;
  return { env: merged, events, deadLetters };
}

/** A clock that only moves when sleep() is called, so wake polling runs instantly. */
export class FakeClock implements Clock {
  sleeps: number[] = [];
  constructor(public ms: number) {}
  now(): number {
    return this.ms;
  }
  async sleep(ms: number): Promise<void> {
    this.sleeps.push(ms);
    this.ms += ms;
  }
}

export function queued(overrides: Partial<QueuedEvent> = {}): QueuedEvent {
  const payload = JSON.stringify({ id: 'evt_1', type: 'customer.subscription.updated', livemode: false });
  return {
    payload,
    event_id: 'evt_1',
    event_type: 'customer.subscription.updated',
    livemode: false,
    received_at: 1_700_000_000_000,
    ...overrides,
  };
}

/** A subscription item's price as Stripe sends it in an event: `product` is an id unless expanded. */
export interface TestPrice {
  id: string;
  lookup_key: string | null;
  metadata: Record<string, string>;
  product?: string | { id: string; metadata: Record<string, string> };
}

export interface TestSubscription {
  object: 'subscription';
  id: string;
  items: { object: 'list'; data: { price: TestPrice }[] };
}

/** A subscription on Provisa's prices, as stripe_setup.py creates them (lookup_key provisa_<plan>_<kind>). */
export function provisaSubscription(): TestSubscription {
  return {
    object: 'subscription',
    id: 'sub_provisa',
    items: {
      object: 'list',
      data: [
        { price: { id: 'price_h', lookup_key: 'provisa_starter_hours', metadata: {}, product: 'prod_h' } },
        { price: { id: 'price_e', lookup_key: 'provisa_starter_egress', metadata: {}, product: 'prod_e' } },
      ],
    },
  };
}

/** A subscription on another product in the same account (AskAmerica keys by metadata sku). */
export function foreignSubscription(): TestSubscription {
  return {
    object: 'subscription',
    id: 'sub_foreign',
    items: {
      object: 'list',
      data: [{ price: { id: 'price_aa', lookup_key: null, metadata: { sku: 'askamerica_pro' }, product: 'prod_aa' } }],
    },
  };
}

export function subscriptionEvent(type: string, sub: unknown, livemode = false): Record<string, unknown> {
  return { id: 'evt_42', object: 'event', type, livemode, data: { object: sub } };
}
