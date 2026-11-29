// Copyright (c) 2026 Kenneth Stott
// Canary: c09dd070-e4ac-4958-a271-063800fd3803
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// The shared limit applied by hand to a list built on Mantine's Combobox (REQ-2367); the standard
// dropdowns in ./Select apply it themselves.

import { DROPDOWN_LIMIT } from "./Select";

/** A list built by hand on Mantine's Combobox: the options to draw, and how many more match. */
export function limitList<T>(items: T[]): { shown: T[]; more: number } {
  return {
    shown: items.slice(0, DROPDOWN_LIMIT),
    more: Math.max(0, items.length - DROPDOWN_LIMIT),
  };
}
