// Copyright (c) 2026 Kenneth Stott
// Canary: f3339ebe-8fa1-4c43-8d4d-f546127aba41
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2281: the Context > Entities page's reads and writes. A feeding table in a domain the caller
// cannot reach comes back as a count, never named.

import { requestFailed, serverMessage } from "../i18n/serverMessage";

const API_BASE = import.meta.env.VITE_API_BASE || "";

/** The normalization rules an entity may declare (provisa/entities/normalize.py). */
export const ENTITY_RULES = [
  "trim",
  "collapse_whitespace",
  "strip_punctuation",
  "digits_only",
  "e164",
  "lowercase",
] as const;
export type EntityRule = (typeof ENTITY_RULES)[number];

export const ENTITY_DISCLOSURES = ["count", "hidden"] as const;
export type EntityDisclosure = (typeof ENTITY_DISCLOSURES)[number];

export const ENTITY_SURVIVORSHIP = ["preferred_source", "most_complete", "most_recent"] as const;
export type EntitySurvivorship = (typeof ENTITY_SURVIVORSHIP)[number];

/** A tagged column feeding an entity, in a domain the caller reaches. */
export interface EntitySource {
  domain_id: string;
  table_id: number;
  table_name: string;
  column_name: string;
}

/** An entity's last refresh (provisa/entities/runner.py ScanStatus). */
export interface EntityScan {
  state: "never" | "running" | "built" | "failed";
  refreshed_at: string | null;
  /** The domains whose links the refresh rebuilt. */
  domains: string[];
  error: string | null;
}

export interface EntitySummary {
  name: string;
  term_id: number;
  definition: string | null;
  rules: EntityRule[];
  disclosure: EntityDisclosure;
  survivorship: EntitySurvivorship;
  /** REQ-2281 MATCHING: the similarity at which a value is also a scored candidate; null: none. */
  fuzzy_threshold: number | null;
  owner: string | null;
  created_at: string | null;
  sources: EntitySource[];
  hidden_sources: number;
  scan: EntityScan;
}

export interface EntityAlias {
  alias: string;
  canonical: string | null;
  negative: boolean;
  reason: string | null;
}

export interface EntityExclusion {
  id: number;
  hub_key: string;
  reason: string;
  excluded_by: string | null;
  reversed: boolean;
  reversal_reason: string | null;
  domain_id: string | null;
  table_name?: string | null;
  column_name?: string | null;
  raw_value?: string | null;
  /** The exclusion's link is in a domain the caller cannot reach: its place is not named. */
  hidden?: boolean;
}

export interface EntityDetail extends EntitySummary {
  can_edit: boolean;
  aliases: EntityAlias[];
  exclusions: EntityExclusion[];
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

const json = (body: unknown): RequestInit => ({ method: "POST", body: JSON.stringify(body) });

export const fetchEntities = () =>
  call<{ can_create: boolean; entities: EntitySummary[] }>("fetchEntities", "/admin/entities");

export const fetchEntity = (name: string) =>
  call<EntityDetail>("fetchEntity", `/admin/entities/${encodeURIComponent(name)}`);

/** The entity each tagged column feeds, by table id and column name. */
export const fetchEntityColumns = () =>
  call<Record<string, Record<string, string>>>("fetchEntityColumns", "/admin/entities/columns");

export const createEntity = (body: {
  term_id: number;
  rules: EntityRule[];
  disclosure: EntityDisclosure;
  survivorship: EntitySurvivorship;
  fuzzy_threshold: number | null;
}) => call<{ name: string }>("createEntity", "/admin/entities", json(body));

export const updateEntity = (
  name: string,
  body: {
    rules?: EntityRule[];
    disclosure?: EntityDisclosure;
    survivorship?: EntitySurvivorship;
    /** null turns fuzzy matching off. */
    fuzzy_threshold?: number | null;
  },
) =>
  call<{ name: string }>("updateEntity", `/admin/entities/${encodeURIComponent(name)}`, {
    method: "PATCH",
    body: JSON.stringify(body),
  });

export const addEntityAlias = (
  name: string,
  body: { alias: string; canonical?: string; negative?: boolean; reason?: string },
) =>
  call<{ name: string }>(
    "addEntityAlias",
    `/admin/entities/${encodeURIComponent(name)}/aliases`,
    json(body),
  );

export const removeEntityAlias = (name: string, alias: string) =>
  call<{ removed: string }>(
    "removeEntityAlias",
    `/admin/entities/${encodeURIComponent(name)}/aliases/${encodeURIComponent(alias)}`,
    { method: "DELETE" },
  );

/** Refresh the entity's hub and links now. */
export const refreshEntity = (name: string) =>
  call<{ name: string; schema_rebuilt: boolean; scan: EntityScan }>(
    "refreshEntity",
    `/admin/entities/${encodeURIComponent(name)}/refresh`,
    { method: "POST" },
  );

export const reverseEntityExclusion = (id: number, reason: string) =>
  call<{ id: number }>(
    "reverseEntityExclusion",
    `/admin/entities/exclusions/${id}/reverse`,
    json({ reason }),
  );

/** REQ-2373: one row of a vetoed pair: its hub row, its table, its identifier column and value,
 * and its name (null when it has none). */
export interface VetoedRow {
  hub_key: string | null;
  source_table: string;
  source_column: string;
  raw_value: string;
  name: string | null;
}

/** REQ-2373: two rows of one domain holding different values of one identifier kind, which no
 * refresh merges; ``joined_by`` is the node that would have joined them. */
export interface VetoedPair {
  entity: string;
  domain_id: string;
  key_space: string;
  joined_by: string;
  score: number;
  rows: [VetoedRow, VetoedRow];
}

/** REQ-2373 (Context Health): every entity's vetoed pairs in the domains the caller reaches; the
 * others are counted in ``hidden_count``. */
export const fetchEntityVetoes = () =>
  call<{ vetoes: VetoedPair[]; hidden_count: number }>(
    "fetchEntityVetoes",
    "/admin/entities/vetoes",
  );
