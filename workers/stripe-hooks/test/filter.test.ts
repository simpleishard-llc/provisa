// Copyright (c) 2026 Kenneth Stott
// Canary: e68e6729-86e3-4924-a025-6bcc1a148362
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { describe, expect, it } from 'vitest';
import { FORWARDED_EVENT_TYPES, classify } from '../src/filter';
import { foreignSubscription, provisaSubscription, subscriptionEvent } from './helpers';

describe('classify: which events reach cloud (REQ-2424)', () => {
  it('forwards exactly the subscription events cloud handles', () => {
    expect([...FORWARDED_EVENT_TYPES].sort()).toEqual([
      'customer.subscription.created',
      'customer.subscription.deleted',
      'customer.subscription.updated',
    ]);
  });

  for (const type of [
    'customer.subscription.created',
    'customer.subscription.updated',
    'customer.subscription.deleted',
  ]) {
    it(`${type}: forwarded when an item's price carries a provisa_ lookup key`, () => {
      expect(classify(subscriptionEvent(type, provisaSubscription()))).toEqual({ forward: true });
    });

    it(`${type}: forwarded when only the egress item is Provisa's`, () => {
      const sub = foreignSubscription();
      sub.items.data.push({ price: { id: 'price_eg', lookup_key: 'provisa_starter_egress', metadata: {} } });
      expect(classify(subscriptionEvent(type, sub))).toEqual({ forward: true });
    });

    it(`${type}: forwarded when the price carries metadata provisa_key`, () => {
      const sub = foreignSubscription();
      sub.items.data[0].price.metadata = { provisa_key: 'provisa_pro_s_hours' };
      expect(classify(subscriptionEvent(type, sub))).toEqual({ forward: true });
    });

    it(`${type}: forwarded when the expanded product carries metadata provisa_key`, () => {
      const sub = foreignSubscription();
      sub.items.data[0].price.product = { id: 'prod_1', metadata: { provisa_key: 'provisa_pro_m_hours' } };
      expect(classify(subscriptionEvent(type, sub))).toEqual({ forward: true });
    });

    it(`${type}: dropped as foreign_price when no item is Provisa's (AskAmerica)`, () => {
      expect(classify(subscriptionEvent(type, foreignSubscription()))).toEqual({
        forward: false,
        reason: 'foreign_price',
      });
    });

    it(`${type}: dropped as foreign_price when the event carries no subscription items`, () => {
      for (const object of [undefined, {}, { object: 'subscription', id: 'sub_1' }, { items: { data: 'x' } }]) {
        expect(classify({ id: 'evt_1', type, livemode: false, data: { object } })).toEqual({
          forward: false,
          reason: 'foreign_price',
        });
      }
    });
  }

  it('does not take a lookup key that merely contains provisa', () => {
    const sub = foreignSubscription();
    sub.items.data[0].price.lookup_key = 'askamerica_provisa_bundle';
    expect(classify(subscriptionEvent('customer.subscription.updated', sub))).toEqual({
      forward: false,
      reason: 'foreign_price',
    });
  });

  for (const type of [
    'checkout.session.completed',
    'invoice.paid',
    'invoice.payment_failed',
    'customer.created',
    'payment_intent.succeeded',
    'price.updated',
    'product.updated',
    'customer.subscription.trial_will_end',
  ]) {
    it(`${type}: dropped as event_type, even when it names a Provisa price`, () => {
      expect(classify(subscriptionEvent(type, provisaSubscription()))).toEqual({
        forward: false,
        reason: 'event_type',
      });
    });
  }
});
