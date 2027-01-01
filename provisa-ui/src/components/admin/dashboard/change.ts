// Copyright (c) 2026 Kenneth Stott
// Canary: 0c5e8a29-4f7b-4d36-9a12-b6e3d8f1c457
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2428: a dashboard card's change over the chosen period, and whether that change is good.

/** Whether a rise in the measure is good (more queries, more cache hits) or bad (a slower p95). */
export type GoodWhen = "up" | "down";

/** A change line: its words, and whether the change is good, bad or neither. */
export interface Change {
  text: string;
  /** null: no direction to judge (no prior figure, or no change). */
  good: boolean | null;
}

/** Whether a move of ``delta`` is good, for a measure that is good when it goes ``goodWhen``. */
export function judge(delta: number, goodWhen: GoodWhen): boolean | null {
  if (delta === 0) return null;
  return delta > 0 === (goodWhen === "up");
}
