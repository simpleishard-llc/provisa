// Copyright (c) 2026 Kenneth Stott
// Canary: eb31c9fa-7ee0-454e-9bef-cd4c1f05ce82
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// Which verified events go on to cloud (REQ-2424). Provisa bills through the maintainer's main
// Stripe account, which also sells AskAmerica, and Stripe delivers every event of an enabled type
// to every endpoint on the account. Queueing a foreign event would wake a suspended cloud only for
// cloud to answer "foreign price" (REQ-1475), so the Worker answers 200 for it and queues nothing.

/** The event types cloud acts on: `_SUBSCRIPTION_EVENTS` in the commerce plugin's router. Cloud
 * answers every other type "ignored", so forwarding one would only wake it. */
export const FORWARDED_EVENT_TYPES: ReadonlySet<string> = new Set([
  'customer.subscription.created',
  'customer.subscription.updated',
  'customer.subscription.deleted',
]);

/** stripe_setup.py keys each Provisa product by `metadata[provisa_key]` and each price by a
 * `lookup_key` of the same value, both `provisa_<plan>_<kind>`. */
const PROVISA_KEY_PREFIX = 'provisa_';

export type DropReason = 'event_type' | 'foreign_price';
export type Verdict = { forward: true } | { forward: false; reason: DropReason };

function record(value: unknown): Record<string, unknown> | null {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null;
}

function isProvisaKey(value: unknown): boolean {
  return typeof value === 'string' && value.startsWith(PROVISA_KEY_PREFIX);
}

/** A price names Provisa by its lookup key, its own metadata, or its product's metadata when the
 * product is expanded (an event carries the product as an id string unless expanded). */
function isProvisaPrice(price: Record<string, unknown>): boolean {
  if (isProvisaKey(price.lookup_key)) return true;
  if (isProvisaKey(record(price.metadata)?.provisa_key)) return true;
  return isProvisaKey(record(record(price.product)?.metadata)?.provisa_key);
}

/** Whether any item of the event's subscription carries a Provisa price. An event whose object
 * holds no item list names no Provisa price. */
function namesProvisaPrice(event: Record<string, unknown>): boolean {
  const items = record(record(record(event.data)?.object)?.items)?.data;
  if (!Array.isArray(items)) return false;
  return items.some((item) => {
    const price = record(record(item)?.price);
    return price !== null && isProvisaPrice(price);
  });
}

export function classify(event: Record<string, unknown>): Verdict {
  if (typeof event.type !== 'string' || !FORWARDED_EVENT_TYPES.has(event.type)) {
    return { forward: false, reason: 'event_type' };
  }
  if (!namesProvisaPrice(event)) return { forward: false, reason: 'foreign_price' };
  return { forward: true };
}
