// Copyright (c) 2026 Kenneth Stott
// Canary: 2b9f64d8-70ce-4a15-93d1-c86e5fa0b7e3
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { getStored, removeStored, setStored } from "../../lib/browserStorage";

// What a list's search box last held, per viewer, per page: a list reopens filtered as it was left.
// Remembering is a convenience only, so blocked or unavailable storage means nothing is remembered.
export function readRemembered(key: string): string | null {
  try {
    return getStored(key);
  } catch {
    return null;
  }
}

export function writeRemembered(key: string, value: string): void {
  try {
    if (value) setStored(key, value);
    else removeStored(key);
  } catch {
    // Blocked storage: the filter holds while the page is open and is not kept.
  }
}

/** The key a page's box named `name` is remembered under. */
export const keyOf = (name: string) => `filter.${window.location.pathname}.${name}`;

/** The name of a page's one box, where the page gives it no other. */
export const DEFAULT_TEST_ID = "filter-input";

/** Remembers what a control beside the page's box wrote into it, as the box does what is typed. */
export const rememberFilter = (value: string) => writeRemembered(keyOf(DEFAULT_TEST_ID), value);
