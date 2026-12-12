// Copyright (c) 2026 Kenneth Stott
// Canary: 4e2a8c71-9b13-4d6f-a057-1c3e9f8b2d46
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2180 (amended 2026-10-28, SUGGEST A PRODUCT FROM A LISTED TABLE): suggesting a data product
// from listed tables of one domain -- the client of provisa/api/admin/product_suggestions_router.py.
// Shapes are the server's (snake_case), never re-derived here.

import { serverMessage, requestFailed } from "../i18n/serverMessage";

const API_BASE = import.meta.env.VITE_API_BASE || "";

export interface SuggestionInput {
  domain_id: string;
  tables: string[];
  reason: string;
}

export interface Suggestion extends SuggestionInput {
  id: number;
  suggested_by: string;
  recipients: string[];
  created_at: string;
  /** REQ-2340: what came of it; null while it waits. */
  outcome: SuggestionOutcome | null;
  product_id: string | null;
  decline_reason: string | null;
  decided_by: string | null;
  decided_at: string | null;
}

export const SUGGESTION_OUTCOMES = ["built", "added", "declined"] as const;
export type SuggestionOutcome = (typeof SUGGESTION_OUTCOMES)[number];

const post = (path: string, what: string, body: unknown): Promise<Suggestion> =>
  readJson(`${API_BASE}/admin/product-suggestions${path}`, what, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });

export const suggestProduct = (input: SuggestionInput) => post("", "suggestProduct", input);

/** Records what came of a suggestion: the product built or added to, or why it was declined. */
export const recordOutcome = (
  id: number,
  decided: { outcome: SuggestionOutcome; product_id?: string | null; reason?: string },
) => post(`/${id}/outcome`, "recordOutcome", decided);

/** How many suggestions name one table (REQ-2180, amended 2026-11-24). */
export interface SuggestionCount {
  table_id: number;
  domain_id: string;
  table_name: string;
  suggestions: number;
}

async function readJson<T>(url: string, what: string, init?: RequestInit): Promise<T> {
  const resp = await (init === undefined ? fetch(url) : fetch(url, init));
  if (!resp.ok) {
    const data = await resp.json().catch(() => ({ detail: resp.statusText }));
    throw new Error(serverMessage(data, requestFailed(what, resp.status)));
  }
  return resp.json() as Promise<T>;
}

/** The counts of the tables of the domains whose suggestions go to the caller: those they
 *  steward and those holding a data product they own. */
export function suggestionCounts(): Promise<SuggestionCount[]> {
  return readJson(`${API_BASE}/admin/product-suggestions/counts`, "suggestionCounts");
}

/** The suggestions the caller made, newest first, each with what came of it. */
export function mySuggestions(): Promise<Suggestion[]> {
  return readJson(`${API_BASE}/admin/product-suggestions/mine`, "mySuggestions");
}

/** The suggestions naming one table, newest first; read by its domain's stewards and owners. */
export function tableSuggestions(domainId: string, tableName: string): Promise<Suggestion[]> {
  const q = new URLSearchParams({ domain_id: domainId, table_name: tableName });
  return readJson(`${API_BASE}/admin/product-suggestions?${q}`, "tableSuggestions");
}
