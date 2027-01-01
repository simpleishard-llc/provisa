// Copyright (c) 2026 Kenneth Stott
// Canary: faa7c786-b807-463f-9a41-26159d6cd3a8
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// Requirements: REQ-1350, REQ-1949

// What an HTTP answer says about itself (the X-Provisa-Warnings header), and whether that is that a
// row limit cut it.

import type { StatementWarning } from "../api/admin";

const WARNINGS_HEADER = "X-Provisa-Warnings";

export function headerWarnings(resp: Response): StatementWarning[] {
  const raw = resp.headers.get(WARNINGS_HEADER);
  if (!raw) return [];
  const parsed: unknown = JSON.parse(raw);
  return Array.isArray(parsed) ? (parsed as StatementWarning[]) : [];
}

/** The server's codes for "this answer was cut at a row limit" (compiler/row_limit.py): cut for
 * certain, or filled to the limit with no way to check for more. */
const ROWS_CUT_CODES: ReadonlySet<string> = new Set([
  "statement.rows_cut",
  "statement.rows_cut_unchecked",
]);

/** The warning that a row limit cut the answer; undefined where none did. */
export function rowsCutWarning(
  warnings: readonly StatementWarning[],
): StatementWarning | undefined {
  return warnings.find((w) => ROWS_CUT_CODES.has(w.code));
}
