// Copyright (c) 2026 Kenneth Stott
// Canary: b0671eeb-9067-4133-abbc-699e8029b9ea
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { afterEach, describe, expect, it, vi } from 'vitest';
import worker from '../src/index';
import { signStripeStyle } from '../src/signature';
import { foreignSubscription, provisaSubscription, subscriptionEvent, testEnv } from './helpers';

const NOW = 1_766_000_000;

function eventBody(livemode: boolean): string {
  return JSON.stringify(subscriptionEvent('customer.subscription.updated', provisaSubscription(), livemode));
}

async function delivery(body: string, secret: string, signedAt = NOW, path = '/stripe'): Promise<Request> {
  return new Request(`https://hooks.provisa.dev${path}`, {
    method: 'POST',
    headers: { 'Stripe-Signature': await signStripeStyle(body, secret, signedAt) },
    body,
  });
}

describe('POST /stripe', () => {
  afterEach(() => vi.useRealTimers());

  it('verifies a test-mode event with the test secret, enqueues the raw body, answers 200', async () => {
    vi.useFakeTimers({ now: NOW * 1000 });
    const { env, events } = testEnv();
    const body = eventBody(false);
    const res = await worker.fetch(await delivery(body, 'whsec_unit_test'), env);
    expect(res.status).toBe(200);
    expect(events.sent).toHaveLength(1);
    expect(events.sent[0].body).toEqual({
      payload: body,
      event_id: 'evt_42',
      event_type: 'customer.subscription.updated',
      livemode: false,
      received_at: NOW * 1000,
    });
    expect(events.sent[0].options).toEqual({ contentType: 'json' });
  });

  it('verifies a live-mode event with the live secret', async () => {
    vi.useFakeTimers({ now: NOW * 1000 });
    const { env, events } = testEnv();
    const res = await worker.fetch(await delivery(eventBody(true), 'whsec_unit_live'), env);
    expect(res.status).toBe(200);
    expect(events.sent[0].body.livemode).toBe(true);
  });

  it('refuses an event signed with the other mode\'s secret, and enqueues nothing', async () => {
    vi.useFakeTimers({ now: NOW * 1000 });
    const { env, events } = testEnv();
    const live = await worker.fetch(await delivery(eventBody(true), 'whsec_unit_test'), env);
    const test = await worker.fetch(await delivery(eventBody(false), 'whsec_unit_live'), env);
    expect(live.status).toBe(400);
    expect(await live.json()).toEqual({ error: 'signature_mismatch' });
    expect(test.status).toBe(400);
    expect(events.sent).toHaveLength(0);
  });

  it('refuses a replay outside the 300 s tolerance', async () => {
    vi.useFakeTimers({ now: NOW * 1000 });
    const { env, events } = testEnv();
    const res = await worker.fetch(await delivery(eventBody(false), 'whsec_unit_test', NOW - 301), env);
    expect(res.status).toBe(400);
    expect(await res.json()).toEqual({ error: 'signature_stale' });
    expect(events.sent).toHaveLength(0);
  });

  it('refuses an unsigned delivery', async () => {
    const { env, events } = testEnv();
    const res = await worker.fetch(
      new Request('https://hooks.provisa.dev/stripe', { method: 'POST', body: eventBody(false) }),
      env,
    );
    expect(res.status).toBe(400);
    expect(await res.json()).toEqual({ error: 'signature_missing' });
    expect(events.sent).toHaveLength(0);
  });

  it('refuses a body that is not a Stripe event', async () => {
    const { env, events } = testEnv();
    for (const [body, error] of [
      ['not json', 'body_not_json'],
      ['null', 'body_not_event'],
      ['{"id":"evt_1","type":"x"}', 'livemode_missing'],
      ['{"livemode":false}', 'event_id_or_type_missing'],
    ]) {
      const res = await worker.fetch(await delivery(body, 'whsec_unit_test'), env);
      expect(res.status).toBe(400);
      expect(await res.json()).toEqual({ error });
    }
    expect(events.sent).toHaveLength(0);
  });

  it('answers 404 off /stripe and 405 for other methods', async () => {
    const { env } = testEnv();
    expect((await worker.fetch(new Request('https://hooks.provisa.dev/other', { method: 'POST' }), env)).status).toBe(404);
    expect((await worker.fetch(new Request('https://hooks.provisa.dev/stripe'), env)).status).toBe(405);
  });

  it('fails the delivery (so Stripe redelivers) when the enqueue fails', async () => {
    vi.useFakeTimers({ now: NOW * 1000 });
    const { env, events } = testEnv();
    events.send = async () => {
      throw new Error('queue unavailable');
    };
    await expect(worker.fetch(await delivery(eventBody(false), 'whsec_unit_test'), env)).rejects.toThrow(
      'queue unavailable',
    );
  });
});

describe('POST /stripe drops events that are not Provisa\'s (REQ-2424)', () => {
  afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  async function dropped(event: Record<string, unknown>): Promise<{ res: Response; queued: number; logs: string[] }> {
    vi.useFakeTimers({ now: NOW * 1000 });
    const logs: string[] = [];
    vi.spyOn(console, 'log').mockImplementation((...args: unknown[]) => {
      logs.push(args.map(String).join(' '));
    });
    const { env, events } = testEnv();
    const res = await worker.fetch(await delivery(JSON.stringify(event), 'whsec_unit_test'), env);
    return { res, queued: events.sent.length, logs };
  }

  for (const type of ['customer.subscription.created', 'customer.subscription.updated', 'customer.subscription.deleted']) {
    it(`${type} on a foreign price: 200, nothing queued, one log line without the payload`, async () => {
      const { res, queued, logs } = await dropped(subscriptionEvent(type, foreignSubscription()));
      expect(res.status).toBe(200);
      expect(await res.json()).toEqual({ received: true, ignored: 'foreign_price' });
      expect(queued).toBe(0);
      expect(logs).toHaveLength(1);
      expect(JSON.parse(logs[0])).toEqual({
        message: 'stripe-hooks: dropped',
        reason: 'foreign_price',
        event_id: 'evt_42',
        event_type: type,
        livemode: false,
      });
      expect(logs[0]).not.toContain('sub_foreign');
      expect(logs[0]).not.toContain('askamerica');
    });

    it(`${type} on a Provisa price: queued, nothing logged as dropped`, async () => {
      const { res, queued, logs } = await dropped(subscriptionEvent(type, provisaSubscription()));
      expect(res.status).toBe(200);
      expect(await res.json()).toEqual({ received: true });
      expect(queued).toBe(1);
      expect(logs).toHaveLength(0);
    });
  }

  for (const type of ['checkout.session.completed', 'invoice.paid', 'customer.created', 'product.updated']) {
    it(`${type}: 200, nothing queued, logged as event_type`, async () => {
      const { res, queued, logs } = await dropped(subscriptionEvent(type, provisaSubscription()));
      expect(res.status).toBe(200);
      expect(await res.json()).toEqual({ received: true, ignored: 'event_type' });
      expect(queued).toBe(0);
      expect(JSON.parse(logs[0]).reason).toBe('event_type');
    });
  }

  it('checks the signature before dropping: a badly signed foreign event is still refused', async () => {
    vi.useFakeTimers({ now: NOW * 1000 });
    const { env, events } = testEnv();
    const body = JSON.stringify(subscriptionEvent('customer.subscription.updated', foreignSubscription()));
    const res = await worker.fetch(await delivery(body, 'whsec_wrong'), env);
    expect(res.status).toBe(400);
    expect(await res.json()).toEqual({ error: 'signature_mismatch' });
    expect(events.sent).toHaveLength(0);
  });
});
