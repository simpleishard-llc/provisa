// Copyright (c) 2026 Kenneth Stott
// Canary: 63c38342-c44b-4cf7-9b76-e3f05545c253
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2340: asking for a role and for read on columns -- the client of
// provisa/api/admin/access_requests_router.py. Shapes are the server's (snake_case).

import { requestFailed, serverMessage } from "../i18n/serverMessage";

const API_BASE = import.meta.env.VITE_API_BASE || "";

export interface ColumnRef {
  domain_id: string;
  table_name: string;
  column_name: string;
}

/** Columns for roles the requester holds (`roles`), or for one new role (`new_role`), which may
 *  be asked for alone. `from_bid`: the declined bid the form was prefilled from. */
export interface AccessRequestInput {
  reason: string;
  new_role?: string;
  roles?: string[];
  columns: ColumnRef[];
  from_bid?: number;
}

/** A form prefilled after a request was declined because its role is too broad. */
export interface NarrowerRole {
  new_role: string;
  reason: string;
  columns: ColumnRef[];
}

export interface RaisedRequest {
  id: number;
  request_type: "role" | "columns";
  status: string;
  payload: { domain_id?: string };
}

/** How far granting a role reaches: who holds it, and the rules that assign it. */
export interface Breadth {
  role_id: string;
  holders: string[];
  count: number;
  rules: BreadthRule[];
}

export type BreadthRule =
  | { kind: "claim"; claim: string; value: string }
  | { kind: "default" }
  | { kind: "auto_join"; email: string };

/** The standard decline reason; the server's word for it. */
export const ROLE_TOO_BROAD = "role_too_broad";

async function read<T>(op: string, path: string, init?: RequestInit): Promise<T> {
  const resp = await fetch(`${API_BASE}/admin/access-requests${path}`, init);
  if (!resp.ok) {
    const data = await resp.json().catch(() => ({ detail: resp.statusText }));
    throw new Error(serverMessage(data, requestFailed(op, resp.status)));
  }
  return resp.json() as Promise<T>;
}

export const requestAccess = (input: AccessRequestInput) =>
  read<RaisedRequest[]>("requestAccess", "", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(input),
  });

/** The form prefilled from the caller's own column request, declined as too broad. */
export const narrowerRoleOfRequest = (id: number) =>
  read<NarrowerRole>("narrowerRole", `/draft?request_id=${id}`);

/** The form prefilled from the caller's own bid, declined as too broad. */
export const narrowerRoleOfBid = (id: number) =>
  read<NarrowerRole>("narrowerRole", `/draft?bid_id=${id}`);
