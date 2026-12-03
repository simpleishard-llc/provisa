// Copyright (c) 2026 Kenneth Stott
// Canary: 8f3d2c71-5b6e-4a90-9d14-6e7a1c0b2f58
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { SOURCE_TYPES } from "../pages/sources/constants";

/**
 * Interpolation values a tour step's copy takes from the product itself, so the numbers it quotes
 * are the picker's real ones in every language and cannot drift. `count` also selects the
 * plural form (`title_one`, `title_other`).
 */
export function stepCopyParams(stepKey: string): { count: number; categories: number } | null {
  if (stepKey !== "step2" && stepKey !== "step3") return null;
  return {
    count: SOURCE_TYPES.length,
    categories: new Set(SOURCE_TYPES.map((s) => s.category)).size,
  };
}
