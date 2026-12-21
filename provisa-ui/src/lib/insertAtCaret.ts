// Copyright (c) 2026 Kenneth Stott
// Canary: beeb5418-8749-4f02-a8e5-6a52c4f45043
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

/**
 * REQ-1795 (amended 2026-12-17): `text` put in `value` at the selection `start`..`end` (a caret
 * when they are equal), and where the caret lands after it. Offsets are UTF-16 code units, as a
 * text field's `selectionStart` counts them, so a joined emoji (👩‍💻) moves the caret past all of it.
 */
export function insertAtCaret(
  value: string,
  start: number,
  end: number,
  text: string,
): { value: string; caret: number } {
  return { value: value.slice(0, start) + text + value.slice(end), caret: start + text.length };
}
