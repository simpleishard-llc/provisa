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

/** How a built-in text entity's type is handled (provisa/entities/text/ner.py HANDLINGS). */
export const TEXT_SCAN_HANDLINGS = ["add", "review", "ignore"] as const;
export type TextScanHandling = (typeof TEXT_SCAN_HANDLINGS)[number];

export const TEXT_SCAN_PLACEMENTS = ["server", "remote"] as const;
export type TextScanPlacement = (typeof TEXT_SCAN_PLACEMENTS)[number];

/**
 * REQ-2282 (amended 2026-12-02): one type the statistical model detects, a built-in text entity
 * of its own (provisa/entities/text/builtin.py).
 */
export interface TextScanType {
  /** The type's key (person, organization, place, product, ...); value types are never listed. */
  type: string;
  /** Its built-in text entity (text_person, ...). */
  entity: string;
  /** The model's labels it gathers (place: GPE, LOC and FAC). */
  labels: string[];
  handling: TextScanHandling;
  /** The table-based entity a mention also resolves against; null: none. */
  resolve_against: string | null;
}

export interface TextScanSettings {
  types: TextScanType[];
  placement: TextScanPlacement;
  /** Texts read afresh per cycle at the placement. */
  budget: number;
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
  types: { type: string; handling: TextScanHandling; resolve_against: string | null }[];
  placement: TextScanPlacement;
  budget: number;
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
