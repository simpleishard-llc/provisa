// Copyright (c) 2026 Kenneth Stott
// Canary: 6ee554ca-3e1b-4605-aebd-ad3e5433fcba
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// POST /stripe: verify the delivery, drop it if it is not Provisa's (filter.ts), else put it on the
// queue, and answer 200. Nothing here waits on cloud, so Stripe gets its answer in milliseconds
// whether cloud is up, waking or suspended.

import { type Env, type QueuedEvent, required, requiredInt } from './env';
import { classify } from './filter';
import { verifyStripeSignature } from './signature';

function reply(status: number, body: Record<string, unknown>): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json', 'Cache-Control': 'no-store' },
  });
}

export async function receive(request: Request, env: Env): Promise<Response> {
  const url = new URL(request.url);
  if (url.pathname !== '/stripe') return reply(404, { error: 'unknown_route' });
  if (request.method !== 'POST') return reply(405, { error: 'method_not_allowed' });

  const body = await request.text();
  let event: { id?: unknown; type?: unknown; livemode?: unknown; data?: unknown };
  try {
    event = JSON.parse(body);
  } catch {
    return reply(400, { error: 'body_not_json' });
  }
  if (event === null || typeof event !== 'object') return reply(400, { error: 'body_not_event' });
  // The mode picks the secret. An event without a boolean livemode is not a Stripe event.
  if (typeof event.livemode !== 'boolean') return reply(400, { error: 'livemode_missing' });
  if (typeof event.id !== 'string' || typeof event.type !== 'string') {
    return reply(400, { error: 'event_id_or_type_missing' });
  }

  const secret = required(env, event.livemode ? 'STRIPE_WEBHOOK_SECRET_LIVE' : 'STRIPE_WEBHOOK_SECRET_TEST');
  const check = await verifyStripeSignature(
    body,
    request.headers.get('Stripe-Signature'),
    secret,
    Math.floor(Date.now() / 1000),
    requiredInt(env, 'SIGNATURE_TOLERANCE_SECONDS'),
  );
  if (check !== 'ok') return reply(400, { error: `signature_${check}` });

  // Checked only after the signature, so an unverified body never earns a 200.
  const verdict = classify(event);
  if (!verdict.forward) {
    // One line per dropped event, never the payload: Workers Logs counts them by reason.
    console.log(
      JSON.stringify({
        message: 'stripe-hooks: dropped',
        reason: verdict.reason,
        event_id: event.id,
        event_type: event.type,
        livemode: event.livemode,
      }),
    );
    return reply(200, { received: true, ignored: verdict.reason });
  }

  const queued: QueuedEvent = {
    payload: body,
    event_id: event.id,
    event_type: event.type,
    livemode: event.livemode,
    received_at: Date.now(),
  };
  // A failed send throws and the runtime answers 500, so Stripe redelivers: nothing is dropped.
  await env.STRIPE_EVENTS.send(queued, { contentType: 'json' });
  return reply(200, { received: true });
}
