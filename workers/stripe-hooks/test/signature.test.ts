// Copyright (c) 2026 Kenneth Stott
// Canary: ae1d1cea-a626-43b2-a512-36aa0217b06f
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { describe, expect, it } from 'vitest';
import { signStripeStyle, verifyStripeSignature } from '../src/signature';

// Computed outside this code (Python hmac): HMAC-SHA256('whsec_test_vector', '1700000000.' + BODY).
const BODY = '{"id":"evt_1","livemode":false}';
const VECTOR = '7fb5f9468363c2aaa9f669c46ba8c9a04317bfbf9756d862a80c1ffb1ec4ade7';
const SECRET = 'whsec_test_vector';
const T = 1_700_000_000;

describe('verifyStripeSignature', () => {
  it('accepts the known vector', async () => {
    expect(await verifyStripeSignature(BODY, `t=${T},v1=${VECTOR}`, SECRET, T, 300)).toBe('ok');
  });

  it('accepts when any one of several v1 signatures matches (secret rotation)', async () => {
    const header = `t=${T},v1=${'0'.repeat(64)},v0=abc,v1=${VECTOR}`;
    expect(await verifyStripeSignature(BODY, header, SECRET, T, 300)).toBe('ok');
  });

  it('rejects another secret', async () => {
    expect(await verifyStripeSignature(BODY, `t=${T},v1=${VECTOR}`, 'whsec_other', T, 300)).toBe('mismatch');
  });

  it('rejects a changed body', async () => {
    expect(await verifyStripeSignature(BODY + ' ', `t=${T},v1=${VECTOR}`, SECRET, T, 300)).toBe('mismatch');
  });

  it('rejects a timestamp outside the tolerance, in either direction', async () => {
    const header = `t=${T},v1=${VECTOR}`;
    expect(await verifyStripeSignature(BODY, header, SECRET, T + 301, 300)).toBe('stale');
    expect(await verifyStripeSignature(BODY, header, SECRET, T - 301, 300)).toBe('stale');
    expect(await verifyStripeSignature(BODY, header, SECRET, T + 300, 300)).toBe('ok');
  });

  it('names a missing or malformed header', async () => {
    expect(await verifyStripeSignature(BODY, null, SECRET, T, 300)).toBe('missing');
    expect(await verifyStripeSignature(BODY, `v1=${VECTOR}`, SECRET, T, 300)).toBe('malformed');
    expect(await verifyStripeSignature(BODY, `t=${T}`, SECRET, T, 300)).toBe('malformed');
    expect(await verifyStripeSignature(BODY, `t=abc,v1=${VECTOR}`, SECRET, T, 300)).toBe('malformed');
  });
});

describe('signStripeStyle', () => {
  it('produces the header Stripe would send, so cloud verifies it unchanged', async () => {
    expect(await signStripeStyle(BODY, SECRET, T)).toBe(`t=${T},v1=${VECTOR}`);
  });
});
