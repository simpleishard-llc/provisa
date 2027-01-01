// Copyright (c) 2026 Kenneth Stott
// Canary: 5a90c1d7-3e84-4fb2-9c66-1d7be20f4a93
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2450 (amended 2026-12-23): one record of an entity, and what the Records tab counts before a
// search (provisa/api/admin/entity_record_router.py), each as the reader may read it.

import { requestFailed, serverMessage } from "../i18n/serverMessage";
import type { ColumnRowNames, TableRowNames } from "../lib/servedNames";
import type { GoldenRecordView, GoldenRecords } from "./entities";

const API_BASE = import.meta.env.VITE_API_BASE || "";

/** A column the reader is served, by its table and its name. */
export interface ColumnPlace extends TableRowNames, ColumnRowNames {
  table_id: number;
}

/** A value kept for the record: the golden column it is kept as, the columns it was read from and
 * the rule that kept it (none: every other name of the record is kept). */
export interface GoldenValue {
  role: "name" | "alias" | "key" | "identifier" | "attribute";
  /** An identifier's kind, or an attribute's name; null for a name, an alias and the key. */
  label: string | null;
  column: string;
  value: string;
  reason: string | null;
  sources: ColumnPlace[];
}

/** A domain's golden record view, with the columns the reader is served and the id each has in
 * column lineage. */
export interface AdoptedView extends Omit<GoldenRecordView, "relationships"> {
  columns: { name: string; lineage: string }[];
}

/** REQ-2375: the rule a source row belongs to its record by. A surrogate: no rule matched the row
 * to another, so the record is its own, under a key made for it. */
export type MatchRule =
  "identity_relationship" | "identifier" | "key" | "name" | "alias" | "surrogate";

/** REQ-2375: a value rows of the record belong by, as one column spells it and the reader reads it.
 * Each spelling is listed once, however many rows hold it. */
export interface Spelling extends ColumnPlace {
  value: string;
  /** How many of the record's rows hold it. */
  rows: number;
  /** The number its equals share; null for a value read masked, which is said to equal nothing. */
  equals: number | null;
}

/** Why a source row belongs to the record. */
export interface MatchEvidence {
  rule: MatchRule;
  /** The values its rule compared, by their places in the record's spellings. */
  values: number[];
  /** The identifier's kind, the key's table or the locator's column; null where the match has none
   * or the reader is not served it. */
  key_space: string | null;
  score: number;
  /** The alias the row was matched by, and the column saying so (none for a steward's). */
  alias: {
    alias: string;
    canonical: string;
    stewards: boolean;
    sources: ColumnPlace[];
  } | null;
  /** The row of an MDM crosswalk table that matched it. */
  reference: (ColumnPlace & { master_id: string; keys: string }) | null;
}

export interface SourceRow extends TableRowNames {
  row: string;
  source_id: string;
  table_id: number;
  /** null: the reader cannot tell the row by its key (not served, masked, or changed since). */
  key: (ColumnPlace & { value: string | null })[] | null;
  values: (ColumnPlace & { value: string | null; role: string; key_space: string | null })[];
  evidence: MatchEvidence;
}

/** Where a record is named in scanned text (REQ-2282): the text column, the text and the score. */
export interface TextMention extends ColumnPlace {
  text: string;
  score: number;
}

export interface EntityRecord {
  entity: string;
  hub_key: string;
  display_name: string | null;
  details: {
    norm_name: string | null;
    first_seen: string | null;
    last_seen: string | null;
    retired: boolean | null;
    excluded: boolean | null;
  };
  golden: {
    values: GoldenValue[];
    /** The record has a name the reader may not read. */
    name_withheld: boolean;
    views: AdoptedView[];
  } & Pick<GoldenRecords, "hidden_count" | "domains" | "request_domains">;
  sources: SourceRow[];
  spellings: Spelling[];
  /** As far as the reader may read the texts, the surest first. */
  mentions: TextMention[];
  /** The type of name found in text whose names are records of the entity. */
  text_type: string | null;
}

/** What went into an entity's records, as the reader may count it. */
export interface RecordCounts {
  /** false: the entity has not been built, so it has no records. */
  built: boolean;
  records: number;
  source_rows: number;
  /** Open alias suggestions; null for a reader who decides none. */
  review: number | null;
}

async function read<T>(op: string, path: string): Promise<T> {
  const resp = await fetch(`${API_BASE}${path}`);
  if (!resp.ok) {
    const body = await resp.json().catch(() => ({ detail: resp.statusText }));
    throw new Error(serverMessage(body, requestFailed(op, resp.status)));
  }
  return resp.json() as Promise<T>;
}

export const fetchEntityRecord = (entity: string, key: string) =>
  read<EntityRecord>(
    "fetchEntityRecord",
    `/admin/entities/${encodeURIComponent(entity)}/record?${new URLSearchParams({ key }).toString()}`,
  );

export const fetchRecordCounts = (entity: string) =>
  read<RecordCounts>("fetchRecordCounts", `/admin/entities/${encodeURIComponent(entity)}/records`);
