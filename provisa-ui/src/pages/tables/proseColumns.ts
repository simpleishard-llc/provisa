// Copyright (c) 2026 Kenneth Stott
// Canary: 7d1e4b92-5c3a-4f86-9b07-e2a6c8d0f134
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1923, REQ-2282 (amended 2026-12-12): which columns of a table being registered are tagged
// natural_language. A source that knows its prose (a message's subject and body) supplies the tag;
// of any other, a sample of the table's rows proposes it, with the key embedding needs and the
// time that says a row was edited. The form shows both and the person may change either before
// saving. Until then the marks are kept on the columns themselves.

import type { TextColumnProposal, TextProposal } from "../../api/admin";
import { toIrType } from "../../irTypes";

/** The system tag that marks a column as prose (provisa/core/models.py SYSTEM_TAGS). */
export const PROSE_TAG = "natural_language";
/** The system tag of the time a row was last modified (provisa/core/nl_timestamp.py). */
const TIMESTAMP_TAG = "nl_timestamp";

/** A column that just missed has at least these many words and this share of differing values:
 * the line of provisa/entities/prose.py (LINE_WORDS, LINE_DIFFERENT). Others are not shown. */
const LINE_WORDS = 3;
const LINE_DIFFERENT = 0.5;

interface Tagged {
  suppliedTags?: string[];
  declinedTags?: string[];
  /** The text tags the registration states for the column (ColumnInput.tags). */
  tags?: string[];
  isPrimaryKey?: boolean;
}

/** A column of a table being registered, as the natural language field reads it. */
export interface TextColumn extends Tagged {
  name: string;
  dataType: string | null;
  subtype?: string | null;
  nativeFilterType?: string | null;
}

/** A table being registered: its columns as marked, and what its sample proposed (null: none was
 * read, or not yet). */
export interface TextTable {
  table: string;
  columns: TextColumn[];
  proposal: TextProposal | null;
}

/** What the person changed: columns as prose or not, and whether the suggested key and the
 * suggested last-modified time are used. */
export interface TextChange {
  prose?: Record<string, boolean>;
  key?: boolean;
  timestamp?: boolean;
}

/** The tags the registration sends for a column: what its source supplies less what the person
 * removed. Undefined where the source supplies none. */
export function keptTags(c: Tagged): string[] | undefined {
  return c.suppliedTags?.filter((tag) => !c.declinedTags?.includes(tag));
}

/** Whether the column's source supplies it as prose. */
const suppliedAsProse = (c: Tagged): boolean => c.suppliedTags?.includes(PROSE_TAG) ?? false;

/** Whether the column is marked as prose. */
export const isProse = (c: Tagged): boolean =>
  (suppliedAsProse(c) ? keptTags(c) : c.tags)?.includes(PROSE_TAG) ?? false;

/** Whether the column is marked as the time its row was last modified. */
export const isTimestamp = (c: Tagged): boolean => c.tags?.includes(TIMESTAMP_TAG) ?? false;

const without = (tags: string[] | undefined, tag: string, add: boolean): string[] => [
  ...(tags ?? []).filter((x) => x !== tag),
  ...(add ? [tag] : []),
];

function withTag<T extends Tagged>(c: T, tag: string, on: boolean): T {
  const tags = without(c.tags, tag, on);
  return { ...c, tags: tags.length > 0 ? tags : undefined };
}

/** The column registered as prose (`on`), or not. */
function withProse<T extends Tagged>(c: T, on: boolean): T {
  return suppliedAsProse(c)
    ? { ...c, declinedTags: without(c.declinedTags, PROSE_TAG, !on) }
    : withTag(c, PROSE_TAG, on);
}

/** `columns` with what the person changed. */
export function changedText<T extends Tagged>(
  columns: T[],
  nameOf: (c: T) => string,
  proposal: TextProposal | null,
  change: TextChange,
): T[] {
  return columns.map((column) => {
    const name = nameOf(column);
    let c = column;
    const prose = change.prose?.[name];
    if (prose !== undefined) c = withProse(c, prose);
    if (change.key !== undefined && name === proposal?.suggestedKey)
      c = { ...c, isPrimaryKey: change.key };
    if (change.timestamp !== undefined && name === proposal?.suggestedTimestamp)
      c = withTag(c, TIMESTAMP_TAG, change.timestamp);
    return c;
  });
}

/** `columns` as the form first shows them, those the sample reads as prose marked, with what the
 * person has changed since. */
export function markedText<T extends Tagged & { name: string }>(
  columns: T[],
  proposal: TextProposal | null,
  change: TextChange,
): T[] {
  const proposed = (proposal?.columns ?? []).filter((c) => c.prose).map((c) => [c.name, true]);
  return changedText(columns, (c) => c.name, proposal, {
    ...change,
    prose: { ...Object.fromEntries(proposed), ...change.prose },
  });
}

/** Whether the table still has no key, so that none of its text can be embedded. */
export function lacksKey(columns: Tagged[], proposal: TextProposal | null): boolean {
  return (
    proposal?.status === "sampled" &&
    proposal.key.length === 0 &&
    !columns.some((c) => c.isPrimaryKey)
  );
}

/** `columns` as they are registered: a table with no key, or with no prose, states no text tag. */
export function registeredText<T extends Tagged>(columns: T[], proposal: TextProposal | null): T[] {
  return !lacksKey(columns, proposal) && columns.some(isProse)
    ? columns
    : columns.map((c) => ({ ...c, tags: undefined }));
}

/** The proposal for one table read from files like the one sampled: a key of one file may repeat
 * in the next, so none is suggested. */
export const overFiles = (proposal: TextProposal): TextProposal => ({
  ...proposal,
  suggestedKey: null,
});

/** The sampled columns the form lists: those proposed, those that just missed, and those with too
 * few values to judge. */
export function listedColumns(proposal: TextProposal | null): TextColumnProposal[] {
  return (proposal?.columns ?? []).filter(
    (c) =>
      c.prose ||
      c.reason === "too_few" ||
      (["few_words", "repeats", "sensitive"].includes(c.reason) &&
        c.words !== null &&
        c.words >= LINE_WORDS &&
        c.different !== null &&
        c.different >= LINE_DIFFERENT),
  );
}

/** The columns the person picks with no proposal for them: those the source supplies, and every
 * text column of a table no sample was read of. */
export function pickedColumns({ columns, proposal }: TextTable): TextColumn[] {
  const unread = proposal?.status === "not_read" || proposal?.status === "failed";
  return columns.filter(
    (c) =>
      suppliedAsProse(c) ||
      (unread && !c.nativeFilterType && !c.subtype && toIrType(c.dataType ?? "") === "text"),
  );
}

/** Whether the form has anything to show of the table's text. */
export const showsText = (table: TextTable): boolean =>
  pickedColumns(table).length > 0 || listedColumns(table.proposal).length > 0;
