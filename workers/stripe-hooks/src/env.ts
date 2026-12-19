// Copyright (c) 2026 Kenneth Stott
// Canary: fc9ada88-4441-47c3-b50a-e37cbf60c817
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

/** One Stripe event as the receiver enqueues it. `payload` is the raw body, byte for byte. */
export interface QueuedEvent {
  payload: string;
  event_id: string;
  event_type: string;
  livemode: boolean;
  received_at: number;
}

/** What the dead-letter queue holds: the event plus why it was given up on. */
export interface DeadLetter extends QueuedEvent {
  reason: 'rejected' | 'retries_exhausted';
  attempts: number;
  last_status: number | null;
  last_error: string | null;
}

export interface Env {
  // Secrets (wrangler secret put). The two Stripe endpoint secrets are separate: an event is
  // verified with the one its own `livemode` names.
  STRIPE_WEBHOOK_SECRET_LIVE: string;
  STRIPE_WEBHOOK_SECRET_TEST: string;
  // Signs each forward in Stripe's header format; cloud's STRIPE_WEBHOOK_SECRET holds the same value.
  FORWARD_SIGNING_SECRET: string;
  // Bearer token of the front door's GET /status and POST /wake (terraform output front_door_status_token).
  FRONT_DOOR_STATUS_TOKEN: string;

  // Vars (wrangler.jsonc).
  CLOUD_WEBHOOK_URL: string;
  FRONT_DOOR_STATUS_URL: string;
  SIGNATURE_TOLERANCE_SECONDS: string;
  MAX_ATTEMPTS: string;
  RETRY_BASE_SECONDS: string;
  RETRY_MAX_SECONDS: string;
  WAKE_WAIT_SECONDS: string;
  WAKE_POLL_SECONDS: string;
  REQUEST_TIMEOUT_SECONDS: string;

  // Queues.
  STRIPE_EVENTS: Queue<QueuedEvent>;
  DEAD_LETTERS: Queue<DeadLetter>;
}

/** A required binding, or an error naming it. A missing setting is a deploy defect, never defaulted. */
export function required(env: Env, name: keyof Env): string {
  const value = env[name];
  if (typeof value !== 'string' || value === '') {
    throw new Error(`stripe-hooks: binding ${String(name)} is not set`);
  }
  return value;
}

/** A required positive integer setting. */
export function requiredInt(env: Env, name: keyof Env): number {
  const raw = required(env, name);
  const value = Number(raw);
  if (!Number.isInteger(value) || value <= 0) {
    throw new Error(`stripe-hooks: binding ${String(name)} must be a positive integer, got ${raw}`);
  }
  return value;
}
