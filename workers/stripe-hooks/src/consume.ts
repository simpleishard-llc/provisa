// Copyright (c) 2026 Kenneth Stott
// Canary: 3a080581-e1aa-4cdf-b2b6-64a3690d233b
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// The queue consumer: make sure cloud is up (the front door's authenticated GET /status and
// POST /wake), then forward each event to cloud's /billing/webhook, re-signed in Stripe's own
// header format with the internal forward secret.
//
// Outcomes per event:
//   2xx                                  -> ack
//   5xx, a connection error, cloud not up -> retry with exponential backoff
//   any other status (4xx)               -> dead-letter queue, reason "rejected"
//   retryable on the last allowed attempt -> dead-letter queue, reason "retries_exhausted"

import { type DeadLetter, type Env, type QueuedEvent, required, requiredInt } from './env';
import { signStripeStyle } from './signature';

export interface Clock {
  /** Milliseconds since the epoch. */
  now(): number;
  sleep(ms: number): Promise<void>;
}

type Failure = { status: number | null; error: string | null };
type CloudState = { up: true } | ({ up: false } & Failure);

function describe(err: unknown): string {
  return err instanceof Error ? `${err.name}: ${err.message}` : String(err);
}

/** The front door's settings, read before any request so a missing one throws rather than retries. */
interface FrontDoor {
  base: string;
  token: string;
  timeoutMs: number;
}

function frontDoorSettings(env: Env): FrontDoor {
  return {
    base: required(env, 'FRONT_DOOR_STATUS_URL').replace(/\/+$/, ''),
    token: required(env, 'FRONT_DOOR_STATUS_TOKEN'),
    timeoutMs: requiredInt(env, 'REQUEST_TIMEOUT_SECONDS') * 1000,
  };
}

function frontDoor(fd: FrontDoor, method: 'GET' | 'POST', path: '/status' | '/wake'): Promise<Response> {
  return fetch(`${fd.base}${path}`, {
    method,
    headers: { Authorization: `Bearer ${fd.token}` },
    signal: AbortSignal.timeout(fd.timeoutMs),
  });
}

async function readStatus(fd: FrontDoor): Promise<CloudState> {
  try {
    const res = await frontDoor(fd, 'GET', '/status');
    if (!res.ok) return { up: false, status: res.status, error: `GET /status answered ${res.status}` };
    const body = (await res.json()) as { all_up?: unknown };
    if (body.all_up === true) return { up: true };
    return { up: false, status: res.status, error: 'cloud not all_up' };
  } catch (err) {
    return { up: false, status: null, error: `GET /status failed: ${describe(err)}` };
  }
}

/** Up now, or woken and polled until up within WAKE_WAIT_SECONDS. */
export async function awaitCloud(env: Env, clock: Clock): Promise<CloudState> {
  const fd = frontDoorSettings(env);
  const waitMs = requiredInt(env, 'WAKE_WAIT_SECONDS') * 1000;
  const pollMs = requiredInt(env, 'WAKE_POLL_SECONDS') * 1000;
  const first = await readStatus(fd);
  if (first.up) return first;
  try {
    const res = await frontDoor(fd, 'POST', '/wake');
    if (!res.ok) return { up: false, status: res.status, error: `POST /wake answered ${res.status}` };
  } catch (err) {
    return { up: false, status: null, error: `POST /wake failed: ${describe(err)}` };
  }
  const deadline = clock.now() + waitMs;
  let last: CloudState = first;
  while (clock.now() < deadline) {
    await clock.sleep(pollMs);
    last = await readStatus(fd);
    if (last.up) return last;
  }
  return last;
}

type ForwardResult = { kind: 'delivered' } | ({ kind: 'retry' | 'reject' } & Failure);

export async function forward(env: Env, event: QueuedEvent, clock: Clock): Promise<ForwardResult> {
  const url = required(env, 'CLOUD_WEBHOOK_URL');
  const timeoutMs = requiredInt(env, 'REQUEST_TIMEOUT_SECONDS') * 1000;
  const signature = await signStripeStyle(
    event.payload,
    required(env, 'FORWARD_SIGNING_SECRET'),
    Math.floor(clock.now() / 1000),
  );
  let res: Response;
  try {
    res = await fetch(url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json; charset=utf-8', 'Stripe-Signature': signature },
      body: event.payload,
      signal: AbortSignal.timeout(timeoutMs),
    });
  } catch (err) {
    return { kind: 'retry', status: null, error: `forward failed: ${describe(err)}` };
  }
  // The body is not needed; cancel it so the connection is released.
  await res.body?.cancel();
  if (res.ok) return { kind: 'delivered' };
  if (res.status >= 500) return { kind: 'retry', status: res.status, error: null };
  return { kind: 'reject', status: res.status, error: null };
}

/** Delay before the next attempt: RETRY_BASE_SECONDS doubled per attempt, capped at RETRY_MAX_SECONDS. */
export function backoffSeconds(env: Env, attempts: number): number {
  const base = requiredInt(env, 'RETRY_BASE_SECONDS');
  const cap = requiredInt(env, 'RETRY_MAX_SECONDS');
  return Math.min(cap, base * 2 ** Math.max(0, attempts - 1));
}

async function deadLetter(
  env: Env,
  message: Message<QueuedEvent>,
  reason: DeadLetter['reason'],
  failure: Failure,
): Promise<void> {
  await env.DEAD_LETTERS.send(
    {
      ...message.body,
      reason,
      attempts: message.attempts,
      last_status: failure.status,
      last_error: failure.error,
    },
    { contentType: 'json' },
  );
  message.ack();
}

async function retryOrGiveUp(env: Env, message: Message<QueuedEvent>, failure: Failure): Promise<void> {
  if (message.attempts >= requiredInt(env, 'MAX_ATTEMPTS')) {
    await deadLetter(env, message, 'retries_exhausted', failure);
    return;
  }
  const delaySeconds = backoffSeconds(env, message.attempts);
  console.warn(
    `stripe-hooks: retry ${message.body.event_id} in ${delaySeconds}s (attempt ${message.attempts}):`,
    failure.status ?? failure.error,
  );
  message.retry({ delaySeconds });
}

export async function consume(batch: MessageBatch<QueuedEvent>, env: Env, clock: Clock): Promise<void> {
  const cloud = await awaitCloud(env, clock);
  for (const message of batch.messages) {
    if (!cloud.up) {
      await retryOrGiveUp(env, message, cloud);
      continue;
    }
    const result = await forward(env, message.body, clock);
    if (result.kind === 'delivered') {
      message.ack();
    } else if (result.kind === 'reject') {
      console.error(`stripe-hooks: cloud rejected ${message.body.event_id} with ${result.status}`);
      await deadLetter(env, message, 'rejected', result);
    } else {
      await retryOrGiveUp(env, message, result);
    }
  }
}
