// Copyright (c) 2026 SimpleIsHard LLC
// Canary: 15c6c4e5-16f9-4044-aff5-663dbce63017
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// A graph's canvas is one tab stop. The arrow keys step through the nodes whose cards hold links,
// opening each one's card; Enter moves into the card, and Escape closes it.

/** The node ``key`` steps to from ``at`` among ``ids`` (round the ends); null for any other key. */
export function stepNode(ids: readonly string[], at: string | null, key: string): string | null {
  if (ids.length === 0) return null;
  const i = at === null ? -1 : ids.indexOf(at);
  switch (key) {
    case "ArrowRight":
    case "ArrowDown":
      return ids[(i + 1) % ids.length];
    case "ArrowLeft":
    case "ArrowUp":
      return ids[i <= 0 ? ids.length - 1 : i - 1];
    case "Home":
      return ids[0];
    case "End":
      return ids[ids.length - 1];
    default:
      return null;
  }
}
