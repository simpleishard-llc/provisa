// Copyright (c) 2026 Kenneth Stott
// Canary: 5d2a7c41-93e8-4f0b-a6d2-1c8e7b39f4a5
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277 rule 13 (amended 2026-12-19): the words RelativeTime shows. This is the one place the UI
// formats a time; relativeTimeGuard.test.ts fails a screen that formats one by hand.

/** A point in time: an ISO string, epoch milliseconds, or a Date. */
export type TimeValue = string | number | Date;

const UNITS: readonly [Intl.RelativeTimeFormatUnit, number][] = [
  ["year", 365 * 86_400_000],
  ["month", 30 * 86_400_000],
  ["week", 7 * 86_400_000],
  ["day", 86_400_000],
  ["hour", 3_600_000],
  ["minute", 60_000],
  ["second", 1_000],
];

export function millis(value: TimeValue): number {
  const ms =
    value instanceof Date ? value.getTime() : typeof value === "number" ? value : Date.parse(value);
  if (Number.isNaN(ms)) throw new Error(`RelativeTime: ${String(value)} is not a time`);
  return ms;
}

/** How far `value` is from `now`, in the largest whole unit, in `language`'s words ("21h ago"). */
export function relativeTime(value: TimeValue, language: string, now: number = Date.now()): string {
  const elapsed = millis(value) - now;
  const format = new Intl.RelativeTimeFormat(language, { numeric: "auto", style: "narrow" });
  for (const [unit, ms] of UNITS) {
    if (Math.abs(elapsed) >= ms) return format.format(Math.trunc(elapsed / ms), unit);
  }
  return format.format(0, "second");
}

/** The exact date and time of `value`, in `language`'s words. */
export function exactTime(value: TimeValue, language: string): string {
  return new Intl.DateTimeFormat(language, { dateStyle: "medium", timeStyle: "medium" }).format(
    millis(value),
  );
}

/** `value`'s date and time to the minute, in `language`'s words: for a time named inside a translated
 * sentence, where RelativeTime cannot stand. */
export function minuteTime(value: TimeValue, language: string): string {
  return new Intl.DateTimeFormat(language, { dateStyle: "medium", timeStyle: "short" }).format(
    millis(value),
  );
}
