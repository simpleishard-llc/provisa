// Copyright (c) 2026 Kenneth Stott
// Canary: db135dd9-2442-4ad1-8820-e493f2066394
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

export interface Row {
  id: number;
  name: string;
}

/** Every row.
 * @table tags=technical,deprecated
 */
export function rows(): Row[] {
  return [];
}
