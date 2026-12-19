// Copyright (c) 2026 Kenneth Stott
// Canary: 103b39dd-f5b6-4930-a208-02497f90b69a
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// Stripe's webhook signature: the Stripe-Signature header is `t=<unix seconds>,v1=<hex>[,v1=<hex>...]`,
// and each v1 is HMAC-SHA256 over `<t>.<raw body>` keyed by the endpoint's signing secret.

const encoder = new TextEncoder();

async function hmacHex(secret: string, message: string): Promise<string> {
  const key = await crypto.subtle.importKey(
    'raw',
    encoder.encode(secret),
    { name: 'HMAC', hash: 'SHA-256' },
    false,
    ['sign'],
  );
  const mac = await crypto.subtle.sign('HMAC', key, encoder.encode(`${message}`));
  return Array.from(new Uint8Array(mac), (b) => b.toString(16).padStart(2, '0')).join('');
}

function constantTimeEqual(a: string, b: string): boolean {
  const left = encoder.encode(a);
  const right = encoder.encode(b);
  if (left.byteLength !== right.byteLength) return false;
  return crypto.subtle.timingSafeEqual(left, right);
}

export type SignatureCheck = 'ok' | 'missing' | 'malformed' | 'stale' | 'mismatch';

/**
 * Check a Stripe-Signature header against the raw body. `nowSeconds` and `toleranceSeconds`
 * bound the timestamp in both directions, so a captured delivery cannot be replayed later.
 */
export async function verifyStripeSignature(
  body: string,
  header: string | null,
  secret: string,
  nowSeconds: number,
  toleranceSeconds: number,
): Promise<SignatureCheck> {
  if (!header) return 'missing';
  let timestamp: string | null = null;
  const candidates: string[] = [];
  for (const part of header.split(',')) {
    const eq = part.indexOf('=');
    if (eq < 0) continue;
    const key = part.slice(0, eq).trim();
    const value = part.slice(eq + 1).trim();
    if (key === 't') timestamp = value;
    else if (key === 'v1') candidates.push(value);
  }
  if (timestamp === null || !/^\d+$/.test(timestamp) || candidates.length === 0) return 'malformed';
  if (Math.abs(nowSeconds - Number(timestamp)) > toleranceSeconds) return 'stale';
  const expected = await hmacHex(secret, `${timestamp}.${body}`);
  return candidates.some((c) => constantTimeEqual(c, expected)) ? 'ok' : 'mismatch';
}

/** A Stripe-Signature header for `body` at `nowSeconds`, in the format Stripe itself sends. */
export async function signStripeStyle(body: string, secret: string, nowSeconds: number): Promise<string> {
  const timestamp = String(Math.floor(nowSeconds));
  return `t=${timestamp},v1=${await hmacHex(secret, `${timestamp}.${body}`)}`;
}
