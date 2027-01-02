// Copyright (c) 2026 Kenneth Stott
// Canary: e856229d-dd05-470e-b147-7860047308e5
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2259: the reads behind the Context group's Tags and Classification pages. Only the tables
// and columns the caller reads are named; the rest come back as a count.

import { requestFailed, serverMessage } from "../i18n/serverMessage";
import { selectedDomainsQuery } from "./selectedDomains";
import type { ClassificationKind } from "./profiler";

const API_BASE = import.meta.env.VITE_API_BASE || "";

/** A table (``column`` null) or a column the caller reads. */
export interface ContextPlace {
  tableId: number;
  tableRef: string;
  column: string | null;
}

/** Where a tag is applied, and what depends on it. */
export interface ContextTagUse {
  id: string;
  usages: ContextPlace[];
  /** The domains it is on that the caller reads; the rest are among ``hiddenUsages``. */
  domains: string[];
  hiddenUsages: number;
  rowFilters: number;
  /** The sensitive kinds whose acceptance assigns the tag: a custom one's label is the org's. */
  classificationKinds: { id: string; label: string; custom: boolean }[];
}

/** A classification kind, and the columns it was detected on. */
export interface ContextClassificationKind extends ClassificationKind {
  detections: ContextPlace[];
  hiddenDetections: number;
}

async function get<T>(op: string, path: string): Promise<T> {
  const resp = await fetch(`${API_BASE}${path}`);
  if (!resp.ok) {
    const body = await resp.json().catch(() => ({ detail: resp.statusText }));
    throw new Error(serverMessage(body, requestFailed(op, resp.status)));
  }
  return resp.json() as Promise<T>;
}

export const fetchContextTags = () =>
  get<{ tags: ContextTagUse[] }>("fetchContextTags", "/admin/context/tags");

export const fetchContextClassification = () =>
  get<{ kinds: ContextClassificationKind[]; checks: string[]; masks: string[] }>(
    "fetchContextClassification",
    "/admin/context/classification",
  );

/** REQ-2259: a table the caller reads, with its detections awaiting a decision. */
export interface AwaitingTable {
  tableId: number;
  tableRef: string;
  awaiting: number;
}

/** REQ-2259 (Context Health): each table's latest profile run's detections no one has decided,
 * per table the caller reads; those on columns it does not read are counted in ``hidden``. */
export const fetchClassificationAwaiting = (domains: ReadonlySet<string> | null) =>
  get<{ tables: AwaitingTable[]; hidden: number }>(
    "fetchClassificationAwaiting",
    `/admin/context/classification/awaiting${selectedDomainsQuery(domains)}`,
  );

/** REQ-2259, REQ-2145: a confirmed tag loss on a column the caller reads -- the tag the column
 * stopped carrying, the term it carried it through (``termId`` null once that term is gone), who
 * confirmed it (null when no member signed) and when. */
export interface TagLoss {
  tableId: number;
  tableRef: string;
  column: string;
  tag: string;
  termId: number | null;
  term: string;
  confirmedBy: string | null;
  confirmedAt: string;
}

/** REQ-2259 (Context Health): the tag losses confirmed since ``cutoff`` (the drift period's start),
 * newest first. ``count`` holds them all; those on columns the caller does not read are counted in
 * ``hidden`` and not listed. */
export const fetchTagsLost = (domains: ReadonlySet<string> | null) =>
  get<{ cutoff: string; count: number; losses: TagLoss[]; hidden: number }>(
    "fetchTagsLost",
    `/admin/context/tags/lost${selectedDomainsQuery(domains)}`,
  );

/** REQ-1387 (amended 2026-11-14): a table or column missing at its source, kept in the model with
 * its links; ``column`` is null for a table missing whole. */
export interface SourceLoss {
  tableId: number;
  tableRef: string;
  column: string | null;
  foundAt: string;
}

/** REQ-1387 (Context Health): what is missing at its source now. ``count`` holds them all; those the
 * caller does not read are counted in ``hidden`` and not listed. */
export const fetchSourceLosses = (domains: ReadonlySet<string> | null) =>
  get<{ count: number; losses: SourceLoss[]; hidden: number }>(
    "fetchSourceLosses",
    `/admin/context/source-losses${selectedDomainsQuery(domains)}`,
  );

/** REQ-2371 (amended 2026-12-03): what lists a relationship as suspicious -- a Cypher name whose
 * relationships disagree on kind, a lookup key with no single referenced row (repeated, or
 * missing), a cycle in a hierarchy, a child with two parents in a many-to-one hierarchy; and REQ-1652
 * (amended 2026-11-06) the one side of any other relationship repeating values. */
export type RelationshipCheck =
  | "name_kinds_disagree"
  | "lookup_key_repeats"
  | "lookup_key_missing"
  | "hierarchy_cycle"
  | "two_parents"
  | "one_to_one_repeats"
  | "one_side_repeats"
  | "identity_across_terms"
  | "identity_names_disagree";

/** One suspicious finding: the relationships it concerns, the Cypher name (the name check's) and
 * its kinds, how many offending values or cycles there are, and the first of them. */
export interface SuspiciousRelationship {
  check: RelationshipCheck;
  relationships: string[];
  name: string | null;
  count: number;
  sample: unknown[];
  kinds: string[];
}

/** REQ-2371 (amended 2026-12-03, kind checks run on demand and on a schedule): the latest
 * scheduled run -- when it ran, each check's count of findings, and the checks it did not run. */
export interface ScheduledRelationshipChecks {
  ran_at: string;
  counts: Record<RelationshipCheck, number>;
  unread: number;
}

/** REQ-2371 (Context Health): the suspicious relationships; ``unread`` counts the data checks
 * not run over a table or column the caller does not read; ``scheduled`` is the latest scheduled
 * run's counts, null before the first. */
export const fetchSuspiciousRelationships = (domains: ReadonlySet<string> | null) =>
  get<{
    suspicious: SuspiciousRelationship[];
    unread: number;
    scheduled: ScheduledRelationshipChecks | null;
  }>(
    "fetchSuspiciousRelationships",
    `/admin/relationships/suspicious${selectedDomainsQuery(domains)}`,
  );

/** REQ-1652 (amended 2026-11-06): each side a relationship declares as its one side that holds
 * values more than once, with how many, as the caller reads them; ``unread`` counts the sides not
 * checked, whose column the caller does not read or reads masked. */
export interface RelationshipRepeats {
  repeats: { end: "source" | "target"; count: number }[];
  unread: number;
}

export const fetchRelationshipRepeats = (relationshipId: string) =>
  get<RelationshipRepeats>(
    "fetchRelationshipRepeats",
    `/admin/relationships/${encodeURIComponent(relationshipId)}/repeats`,
  );

/** A term edge as the consistency counts list it: its two terms by id and name, and its type. */
export interface ConsistencyTermEdge {
  from_term_id: number;
  from_name: string;
  to_term_id: number;
  to_name: string;
  rel_type: string;
}

/** A pair of terms with the uncovered table relationships between their groundings: counted at
 * the most specific pair (``specific``) or summed for broader concepts. ``count`` holds them all;
 * ``relationships`` lists those whose tables the caller reads. */
export interface UncoveredPair {
  terms: [number, number];
  names: [string, string];
  specific: boolean;
  count: number;
  relationships: string[];
}

/** A table relationship whose tables' class terms include a draft, waiting on its approval:
 * listed when the caller reads both its tables, with the draft terms the caller reads. */
export interface WaitingRelationship {
  id: string;
  terms: { id: number; name: string }[];
}

/** REQ-2281 rules 7 and 8 (Context Health): the consistency counts between table relationships,
 * the meaning graph and the instance graph. */
export interface RelationshipConsistency {
  uncovered: { count: number; pairs: UncoveredPair[] };
  unstated: ConsistencyTermEdge[];
  no_entity_edges: ConsistencyTermEdge[];
  waiting: { count: number; relationships: WaitingRelationship[] };
  proposed: ConsistencyTermEdge[];
  keyed: string[];
}

export const fetchRelationshipConsistency = (domains: ReadonlySet<string> | null) =>
  get<RelationshipConsistency>(
    "fetchRelationshipConsistency",
    `/admin/relationships/consistency${selectedDomainsQuery(domains)}`,
  );

/** REQ-1387 (amended 2026-12-07, COVERAGE STATES): the four coverage counts of the non-technical
 * columns, the uncovered split into described and undescribed. */
export interface CoverageCounts {
  covered: number;
  provisional: number;
  notModeled: number;
  uncoveredDescribed: number;
  uncoveredUndescribed: number;
}

/** An uncovered column the caller reads, and whether it has a description. */
export interface UncoveredColumn {
  tableId: number;
  tableRef: string;
  column: string;
  described: boolean;
}

/** REQ-1387 (Context Health): the coverage counts of the domains in view, the coverage percentage
 * (covered and provisional over the columns that are not not-modeled; null when there is none),
 * the operator's target (null unless set), and the uncovered columns the caller reads; the rest
 * are counted in ``hidden``. */
export const fetchColumnCoverage = (domains: ReadonlySet<string> | null) =>
  get<{
    counts: CoverageCounts;
    percent: number | null;
    target: number | null;
    uncovered: UncoveredColumn[];
    hidden: number;
  }>("fetchColumnCoverage", `/admin/context/coverage${selectedDomainsQuery(domains)}`);
