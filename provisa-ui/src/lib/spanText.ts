// Copyright (c) 2026 Kenneth Stott
// Canary: 5a1c8e3f-6b29-4d70-9e14-8f2b7c3d6a95
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2054 (TRIGGER LOAD): how long something took, as the load view shows it.

/** A span of milliseconds as a reader takes it in: ms under a second, then s, min and h. */
export function spanText(ms: number): string {
  if (ms < 1000) return `${Math.round(ms)} ms`;
  if (ms < 60_000) return `${(ms / 1000).toFixed(1)} s`;
  if (ms < 3_600_000) return `${(ms / 60_000).toFixed(1)} min`;
  return `${(ms / 3_600_000).toFixed(1)} h`;
}
