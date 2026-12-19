// Copyright (c) 2026 Kenneth Stott
// Canary: 85bb3495-efc7-4ad2-97ce-ffd90e25490e
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// What the RelativeTime guard reads out of one source file (relativeTimeGuard.test.ts): each place
// that formats a point in time by hand instead of through RelativeTime (REQ-2277 rule 13). A hand
// format is any of:
// - `toLocaleDateString(` or `toLocaleTimeString(` (only a Date has them);
// - `Intl.DateTimeFormat`;
// - `toLocaleString(` on `new Date(...)`, or on a name that says it holds a time (`endsAt`,
//   `runTime`, `startDate`). A number's `toLocaleString` (a row count) is not a time.

export interface HandFormattedTime {
  line: number;
  text: string;
}

const PATTERNS: readonly RegExp[] = [
  /\.toLocale(?:Date|Time)String\(/g,
  /\bIntl\.DateTimeFormat\b/g,
  /\bnew Date\((?:[^()]|\([^()]*\))*\)\s*\.toLocaleString\(/g,
  /\b\w*(?:At|Time|Date)\.toLocaleString\(/g,
];

/** Every hand-formatted time in `source`, in source order. */
export function handFormattedTimes(source: string): HandFormattedTime[] {
  const lines = source.split("\n");
  const found: HandFormattedTime[] = [];
  lines.forEach((text, i) => {
    const trimmed = text.trim();
    if (trimmed.startsWith("//") || trimmed.startsWith("*")) return;
    for (const pattern of PATTERNS) {
      for (const _ of text.matchAll(pattern)) found.push({ line: i + 1, text: trimmed });
    }
  });
  return found;
}
