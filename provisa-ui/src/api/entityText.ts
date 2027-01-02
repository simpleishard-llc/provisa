// Copyright (c) 2026 Kenneth Stott
// Canary: 7b4d9e2c-1a6f-4c8b-9e3d-5f0a2c7e8b14
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2282: entities found in text -- the org's statistical entity type setting, the scanner's
// status line and a scan on demand (provisa/api/admin/entity_text_router.py).

import { requestFailed, serverMessage } from "../i18n/serverMessage";
import { changesTables } from "./servedTables";

const API_BASE = import.meta.env.VITE_API_BASE || "";

/** How a type of name found in text is handled (provisa/entities/text/ner.py HANDLINGS). */
export const TEXT_SCAN_HANDLINGS = ["add", "review", "ignore"] as const;
export type TextScanHandling = (typeof TEXT_SCAN_HANDLINGS)[number];

export const TEXT_SCAN_PLACEMENTS = ["server", "remote"] as const;
export type TextScanPlacement = (typeof TEXT_SCAN_PLACEMENTS)[number];

/**
 * REQ-2282: one type of name the statistical model detects (provisa/entities/text/builtin.py).
 */
export interface TextScanType {
  /** The type's key (person, organization, place, product, ...); value types are never listed. */
  type: string;
  /** The key its names are recorded under (text_person, ...). */
  entity: string;
  /** The entity its names are records of; null before its first name is added. */
  own: string | null;
  /** The model's labels it gathers (place: GPE, LOC and FAC). */
  labels: string[];
  handling: TextScanHandling;
  /** The table-based entities a mention also resolves against, in the order they are offered. */
  resolve_against: string[];
}

export interface TextScanSettings {
  types: TextScanType[];
  placement: TextScanPlacement;
  /** Texts read afresh per cycle at the placement. */
  budget: number;
  /** Minutes from one cycle's start to the next's. */
  interval_minutes: number;
  /** The table-based entities a type may resolve against. */
  entities: string[];
  can_edit: boolean;
}

export interface TextScanItem {
  table_id: number;
  domain_id: string;
  table_name: string;
  column_name: string;
  names: string[] | null;
  current: boolean;
  scanned_at: string | null;
  pending: number | null;
  error: string | null;
}

export interface TextScanStatus {
  /** The scanner's progress as one line. */
  line: string;
  items: TextScanItem[];
  can_scan: boolean;
}

/** A name the statistical model found (GET /found-values). */
export interface FoundName {
  /** Its type's key (text_person, ...). */
  entity: string;
  /** The name as its type's name rules normalize it: with the entity, what identifies it. */
  norm_value: string;
  display_value: string;
  confidence: number;
  mentions: number;
  /** A few spellings it was found under. */
  examples: string[];
  approved: boolean;
  rejected: boolean;
  /** The name of its own type (normalized) it is an alias of. */
  alias_of: string | null;
  /** The table-based entities it was given to: a row of its own there, or an alias of `canonical`. */
  resolved_to: { entity: string; canonical?: string }[];
}

/**
 * REQ-2282 (amended 2026-12-26): what a steward makes of found names (provisa/entities/text/
 * decisions.py): rows of their type, none, rows of each of `entities`, or aliases of `canonical`, a
 * name of `entity`.
 */
export type FoundNameDecision =
  | { decision: "keep" | "reject" }
  | { decision: "add"; entities: string[] }
  | { decision: "alias"; entity: string; canonical: string };

/** What a name of one type may be given to. */
export interface FoundNameChoices {
  /** The entity the type's names are records of; null before its first name is added. */
  own: string | null;
  /** The entities its type resolves against, in order; only an open one takes a new row. */
  against: { entity: string; open: boolean }[];
  /** The decision a waiting name is expected to get; null where there is no settled answer. */
  expected: FoundNameDecision | null;
}

/**
 * REQ-2282 (amended 2026-12-27, NAME ALREADY TAKEN): a type whose names wait because a term of its
 * plain name exists: a steward chooses once for it.
 */
export interface UndecidedType {
  type: string;
  /** Its key (text_place, ...). */
  entity: string;
  /** The type's plain name, which a term holds. */
  name: string;
  /** The name a separate term would take. */
  separate: string;
  /** The terms holding the name; one whose entity takes no new record is not open. */
  terms: { term_id: number; name: string; domains: string[]; is_entity: boolean; open: boolean }[];
}

export interface FoundNames {
  can_decide: boolean;
  /** By type key; a steward's only. */
  choices: Record<string, FoundNameChoices>;
  undecided: UndecidedType[];
  /** Names found in texts the reader may not read whole. */
  hidden_count: number;
  values: FoundName[];
}

async function call<T>(op: string, path: string, init?: RequestInit): Promise<T> {
  const resp = await fetch(`${API_BASE}${path}`, {
    ...init,
    headers: init?.body ? { "Content-Type": "application/json" } : undefined,
  });
  if (!resp.ok) {
    const body = await resp.json().catch(() => ({ detail: resp.statusText }));
    throw new Error(serverMessage(body, requestFailed(op, resp.status)));
  }
  return resp.json() as Promise<T>;
}

export const fetchTextScanSettings = () =>
  call<TextScanSettings>("fetchTextScanSettings", "/admin/entity-text/settings");

export const saveTextScanSettings = (body: {
  types: { type: string; handling: TextScanHandling; resolve_against: string[] }[];
  placement: TextScanPlacement;
  budget: number;
  interval_minutes: number;
}) =>
  changesTables(
    call<TextScanSettings>("saveTextScanSettings", "/admin/entity-text/settings", {
      method: "PUT",
      body: JSON.stringify(body),
    }),
  );

export const fetchTextScanStatus = () =>
  call<TextScanStatus>("fetchTextScanStatus", "/admin/entity-text/status");

/** Scan every tagged item now, outside the budget. */
export const scanTextNow = () =>
  changesTables(
    call<TextScanStatus>("scanTextNow", "/admin/entity-text/scan", {
      method: "POST",
      body: JSON.stringify({}),
    }),
  );

export const fetchFoundNames = () =>
  call<FoundNames>("fetchFoundNames", "/admin/entity-text/found-values");

/** Decide each name, all of them or, where one is refused, none. */
export const decideFoundNames = (
  items: { entity: string; norm_value: string }[],
  decision: FoundNameDecision,
) =>
  changesTables(
    call<{ decided: number }>("decideFoundNames", "/admin/entity-text/found-values/decide", {
      method: "POST",
      body: JSON.stringify({ items, ...decision }),
    }),
  );

/** The entity the names of the type under `entity` are records of: the existing term's, or (null)
 * a separate one's, named for its origin. */
export const chooseTypeEntity = (entity: string, termId: number | null) =>
  changesTables(
    call<{ entity: string }>("chooseTypeEntity", "/admin/entity-text/types/choose", {
      method: "POST",
      body: JSON.stringify({ entity, term_id: termId }),
    }),
  );
