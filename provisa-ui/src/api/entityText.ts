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

const API_BASE = import.meta.env.VITE_API_BASE || "";

/** How a statistical entity type is handled (provisa/entities/text/ner.py HANDLINGS). */
export const TEXT_SCAN_HANDLINGS = ["ignore", "link_only", "review", "add"] as const;
export type TextScanHandling = (typeof TEXT_SCAN_HANDLINGS)[number];

export const TEXT_SCAN_PLACEMENTS = ["server", "remote"] as const;
export type TextScanPlacement = (typeof TEXT_SCAN_PLACEMENTS)[number];

export interface TextScanType {
  /** The model's entity type (PERSON, ORG, ...); value types are never listed. */
  type: string;
  /** The entity the type is mapped to; null: none, so the type can only be ignored. */
  entity: string | null;
  handling: TextScanHandling;
}

export interface TextScanSettings {
  types: TextScanType[];
  placement: TextScanPlacement;
  /** Texts read afresh per cycle at the placement. */
  budget: number;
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
  types: TextScanType[];
  placement: TextScanPlacement;
  budget: number;
}) =>
  call<TextScanSettings>("saveTextScanSettings", "/admin/entity-text/settings", {
    method: "PUT",
    body: JSON.stringify(body),
  });

export const fetchTextScanStatus = () =>
  call<TextScanStatus>("fetchTextScanStatus", "/admin/entity-text/status");

/** Scan every tagged item now, outside the budget. */
export const scanTextNow = () =>
  call<TextScanStatus>("scanTextNow", "/admin/entity-text/scan", {
    method: "POST",
    body: JSON.stringify({}),
  });
