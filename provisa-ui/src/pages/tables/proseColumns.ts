// Copyright (c) 2026 Kenneth Stott
// Canary: 7d1e4b92-5c3a-4f86-9b07-e2a6c8d0f134
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1923, REQ-2282 (amended 2026-12-12): a source supplies natural_language for the columns of a
// table that are prose (a message's subject and body), and registering the table applies it. The
// form shows those columns and the person may remove one before saving.

/** The system tag that marks a column as prose (provisa/core/models.py SYSTEM_TAGS). */
export const PROSE_TAG = "natural_language";

interface Tagged {
  suppliedTags?: string[];
  declinedTags?: string[];
}

/** The tags the registration sends for a column: what its source supplies less what the person
 * removed. Undefined where the source supplies none. */
export function keptTags(c: Tagged): string[] | undefined {
  return c.suppliedTags?.filter((tag) => !c.declinedTags?.includes(tag));
}

/** Whether the column's source supplies it as prose. */
export const suppliedAsProse = (c: Tagged): boolean => c.suppliedTags?.includes(PROSE_TAG) ?? false;

/** The column registered as prose (`on`), or not. */
export function withProse<T extends Tagged>(c: T, on: boolean): T {
  if (!suppliedAsProse(c)) return c;
  const others = (c.declinedTags ?? []).filter((tag) => tag !== PROSE_TAG);
  return { ...c, declinedTags: on ? others : [...others, PROSE_TAG] };
}
