// Copyright (c) 2026 Kenneth Stott
// Canary: 24a8ad06-5be7-4971-8c57-a7e26688c74e
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// What a chart of rows draws: each value's bar, how a cell is written and how many rows are shown.
// It imports nothing, so that the graph-render bundle, which draws an agent's chart image
// (REQ-2478), draws the same chart as the page.

export interface Bar {
  /** Where the bar starts along the track and how long it is, in percent of it. */
  start: number;
  length: number;
}

/** Each value's bar on one scale that always holds zero; a missing value has none. */
export function barsOf(values: readonly unknown[]): (Bar | null)[] {
  const numbers = values.map((v) => (v === null || v === undefined ? null : Number(v)));
  const known = numbers.filter((n): n is number => n !== null);
  const low = Math.min(0, ...known);
  const span = Math.max(0, ...known) - low;
  return numbers.map((n) =>
    n === null
      ? null
      : span === 0
        ? { start: 0, length: 0 }
        : { start: ((Math.min(n, 0) - low) / span) * 100, length: (Math.abs(n) / span) * 100 },
  );
}

/** The rows shown from the start of a long result. */
export const TOP_LIMIT = 100;

/** Cypher/GraphQL group-by rows carry nested maps and lists (a `nodes` collection, a related
 *  entity map); String() renders those as "[object Object]", so they are serialized instead. */
export function formatCell(v: unknown): string {
  if (v === null || v === undefined) return "";
  return typeof v === "object" ? JSON.stringify(v) : String(v);
}
