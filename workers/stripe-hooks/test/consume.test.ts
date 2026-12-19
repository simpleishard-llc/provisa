// Copyright (c) 2026 Kenneth Stott
// Canary: 32739193-343d-4dc2-808d-90b33125809b
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { createExecutionContext, createMessageBatch, getQueueResult } from 'cloudflare:test';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { backoffSeconds, consume } from '../src/consume';
import type { QueuedEvent } from '../src/env';
import { verifyStripeSignature } from '../src/signature';
import { FakeClock, queued, testEnv } from './helpers';

const STATUS = 'https://cloud.provisa.dev:9443/status';
const WAKE = 'https://cloud.provisa.dev:9443/wake';
const HOOK = 'https://cloud.provisa.dev/billing/webhook';
const START_MS = 1_766_000_000_000;

type Call = { url: string; method: string; headers: Headers; body: string | null };
type Route = (call: Call) => Response | Promise<Response>;

/** Every outbound fetch goes through here; an unrouted URL fails the test, so nothing reaches a real host. */
function routeFetch(routes: Record<string, Route | Route[]>): Call[] {
  const calls: Call[] = [];
  const seen: Record<string, number> = {};
  vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
    const request = new Request(input as RequestInfo, init as RequestInit);
    const call: Call = {
      url: request.url,
      method: request.method,
      headers: request.headers,
      body: request.method === 'GET' ? null : await request.text(),
    };
    calls.push(call);
    const route = routes[request.url];
    if (!route) throw new Error(`unrouted fetch ${request.method} ${request.url}`);
    if (Array.isArray(route)) {
      const n = seen[request.url] ?? 0;
      seen[request.url] = n + 1;
      return route[Math.min(n, route.length - 1)](call);
    }
    return route(call);
  });
  return calls;
}

const json = (status: number, body: unknown): Route => () =>
  new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });
const up = json(200, { coordinator: 'RUNNING', all_up: true });
const down = json(200, { coordinator: 'SUSPENDED', all_up: false });
const accepted = json(202, { status: 'RESUMING' });
const status = (code: number): Route => () => new Response('x', { status: code });
const refused: Route = () => {
  throw new TypeError('Network connection lost.');
};

function batchOf(...messages: { body: QueuedEvent; attempts: number; id?: string }[]) {
  return createMessageBatch<QueuedEvent>(
    'provisa-stripe-events',
    messages.map((m, i) => ({ id: m.id ?? `msg-${i}`, timestamp: new Date(START_MS), attempts: m.attempts, body: m.body })),
  );
}

async function run(messages: { body: QueuedEvent; attempts: number; id?: string }[]) {
  const { env, deadLetters } = testEnv();
  const clock = new FakeClock(START_MS);
  const batch = batchOf(...messages);
  // getQueueResult() records which messages were retried but not their delay, so the delay is read
  // from the retry() calls themselves (the spy calls through to the real method).
  const spies = batch.messages.map((m) => ({ id: m.id, spy: vi.spyOn(m, 'retry') }));
  const ctx = createExecutionContext();
  await consume(batch, env, clock);
  const result = await getQueueResult(batch, ctx);
  const retried = spies.flatMap(({ id, spy }) =>
    spy.mock.calls.map((args) => ({ msgId: id, delaySeconds: args[0]?.delaySeconds })),
  );
  expect(result.retryMessages.map((r) => r.msgId)).toEqual(retried.map((r) => r.msgId));
  return { result, retried, deadLetters, clock };
}

describe('queue consumer', () => {
  beforeEach(() => vi.restoreAllMocks());
  afterEach(() => vi.restoreAllMocks());

  it('forwards the raw body to cloud, re-signed with the forward secret, and acks', async () => {
    const calls = routeFetch({ [STATUS]: up, [HOOK]: status(200) });
    const event = queued();
    const { result, deadLetters } = await run([{ body: event, attempts: 1 }]);

    expect(result.explicitAcks).toEqual(['msg-0']);
    expect(result.retryMessages).toEqual([]);
    expect(deadLetters.sent).toEqual([]);

    const forward = calls.find((c) => c.url === HOOK)!;
    expect(forward.method).toBe('POST');
    expect(forward.body).toBe(event.payload);
    expect(forward.headers.get('Content-Type')).toBe('application/json; charset=utf-8');
    const signature = forward.headers.get('Stripe-Signature');
    // Cloud verifies it with the forward secret and a fresh timestamp, exactly as it verifies Stripe.
    expect(await verifyStripeSignature(event.payload, signature, 'whsec_unit_forward', START_MS / 1000, 300)).toBe('ok');
    expect(await verifyStripeSignature(event.payload, signature, 'whsec_unit_test', START_MS / 1000, 300)).toBe('mismatch');
  });

  it('sends the status token to the front door and does not wake a cloud that is up', async () => {
    const calls = routeFetch({ [STATUS]: up, [HOOK]: status(200) });
    await run([{ body: queued(), attempts: 1 }]);
    const statusCall = calls.find((c) => c.url === STATUS)!;
    expect(statusCall.method).toBe('GET');
    expect(statusCall.headers.get('Authorization')).toBe('Bearer unit-status-token');
    expect(calls.some((c) => c.url === WAKE)).toBe(false);
  });

  it('wakes a suspended cloud, polls until all_up, then forwards', async () => {
    const calls = routeFetch({ [STATUS]: [down, down, down, up], [WAKE]: accepted, [HOOK]: status(200) });
    const { result, clock } = await run([{ body: queued(), attempts: 1 }]);

    expect(result.explicitAcks).toEqual(['msg-0']);
    const order = calls.map((c) => `${c.method} ${c.url}`);
    expect(order).toEqual([`GET ${STATUS}`, `POST ${WAKE}`, `GET ${STATUS}`, `GET ${STATUS}`, `GET ${STATUS}`, `POST ${HOOK}`]);
    expect(calls[1].headers.get('Authorization')).toBe('Bearer unit-status-token');
    expect(clock.sleeps).toEqual([10_000, 10_000, 10_000]);
  });

  it('retries the batch with backoff when cloud does not come up within WAKE_WAIT_SECONDS', async () => {
    const calls = routeFetch({ [STATUS]: down, [WAKE]: accepted });
    const { result, retried, deadLetters, clock } = await run([
      { body: queued(), attempts: 1, id: 'a' },
      { body: queued({ event_id: 'evt_2' }), attempts: 3, id: 'b' },
    ]);

    expect(result.explicitAcks).toEqual([]);
    expect(retried).toEqual([
      { msgId: 'a', delaySeconds: 30 },
      { msgId: 'b', delaySeconds: 120 },
    ]);
    expect(deadLetters.sent).toEqual([]);
    expect(calls.some((c) => c.url === HOOK)).toBe(false);
    // 360 s of waiting in 10 s polls.
    expect(clock.sleeps.reduce((a, b) => a + b, 0)).toBe(360_000);
  });

  it('retries when the front door cannot be reached or refuses the token', async () => {
    routeFetch({ [STATUS]: refused, [WAKE]: refused });
    let { retried } = await run([{ body: queued(), attempts: 2 }]);
    expect(retried).toEqual([{ msgId: 'msg-0', delaySeconds: 60 }]);

    vi.restoreAllMocks();
    routeFetch({ [STATUS]: status(401), [WAKE]: status(401) });
    ({ retried } = await run([{ body: queued(), attempts: 1 }]));
    expect(retried).toEqual([{ msgId: 'msg-0', delaySeconds: 30 }]);
  });

  it('retries a 5xx (503 included) with exponential backoff', async () => {
    for (const code of [500, 502, 503]) {
      vi.restoreAllMocks();
      routeFetch({ [STATUS]: up, [HOOK]: status(code) });
      const { result, retried, deadLetters } = await run([{ body: queued(), attempts: 4 }]);
      expect(result.explicitAcks).toEqual([]);
      expect(retried).toEqual([{ msgId: 'msg-0', delaySeconds: 240 }]);
      expect(deadLetters.sent).toEqual([]);
    }
  });

  it('retries a connection error on the forward', async () => {
    routeFetch({ [STATUS]: up, [HOOK]: refused });
    const { retried } = await run([{ body: queued(), attempts: 1 }]);
    expect(retried).toEqual([{ msgId: 'msg-0', delaySeconds: 30 }]);
  });

  it('dead-letters a 4xx at once, without retrying', async () => {
    routeFetch({ [STATUS]: up, [HOOK]: status(400) });
    const event = queued();
    const { result, deadLetters } = await run([{ body: event, attempts: 1 }]);
    expect(result.explicitAcks).toEqual(['msg-0']);
    expect(result.retryMessages).toEqual([]);
    expect(deadLetters.sent).toEqual([
      {
        body: { ...event, reason: 'rejected', attempts: 1, last_status: 400, last_error: null },
        options: { contentType: 'json' },
      },
    ]);
  });

  it('dead-letters a retryable failure on the last allowed attempt', async () => {
    routeFetch({ [STATUS]: up, [HOOK]: status(503) });
    const event = queued();
    const { result, deadLetters } = await run([{ body: event, attempts: 20 }]);
    expect(result.explicitAcks).toEqual(['msg-0']);
    expect(result.retryMessages).toEqual([]);
    expect(deadLetters.sent.map((d) => d.body)).toEqual([
      { ...event, reason: 'retries_exhausted', attempts: 20, last_status: 503, last_error: null },
    ]);
  });

  it('dead-letters on the last attempt when cloud never came up, naming why', async () => {
    routeFetch({ [STATUS]: refused, [WAKE]: refused });
    const { deadLetters } = await run([{ body: queued(), attempts: 20 }]);
    expect(deadLetters.sent).toHaveLength(1);
    expect(deadLetters.sent[0].body.reason).toBe('retries_exhausted');
    expect(deadLetters.sent[0].body.last_status).toBeNull();
    expect(deadLetters.sent[0].body.last_error).toBe('POST /wake failed: TypeError: Network connection lost.');
  });

  it('settles each message of a batch on its own', async () => {
    routeFetch({ [STATUS]: up, [HOOK]: [status(200), status(503), status(404)] });
    const { result, retried, deadLetters } = await run([
      { body: queued({ event_id: 'evt_a' }), attempts: 1, id: 'a' },
      { body: queued({ event_id: 'evt_b' }), attempts: 1, id: 'b' },
      { body: queued({ event_id: 'evt_c' }), attempts: 1, id: 'c' },
    ]);
    expect(result.explicitAcks.sort()).toEqual(['a', 'c']);
    expect(retried).toEqual([{ msgId: 'b', delaySeconds: 30 }]);
    expect(deadLetters.sent.map((d) => d.body.event_id)).toEqual(['evt_c']);
  });
});

describe('backoffSeconds', () => {
  it('doubles from RETRY_BASE_SECONDS and caps at RETRY_MAX_SECONDS', () => {
    const { env } = testEnv();
    expect([1, 2, 3, 4, 5, 6, 7, 8, 20].map((n) => backoffSeconds(env, n))).toEqual([
      30, 60, 120, 240, 480, 960, 1800, 1800, 1800,
    ]);
  });
});

describe('settings', () => {
  it('refuses to run with a setting missing, instead of defaulting it', async () => {
    routeFetch({ [STATUS]: up, [HOOK]: status(200) });
    const { env } = testEnv();
    const broken = { ...env, CLOUD_WEBHOOK_URL: '' };
    await expect(
      consume(batchOf({ body: queued(), attempts: 1 }), broken, new FakeClock(START_MS)),
    ).rejects.toThrow('binding CLOUD_WEBHOOK_URL is not set');
  });
});
