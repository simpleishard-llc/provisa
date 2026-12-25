// Copyright (c) 2026 Kenneth Stott
// Canary: 0e6b3c18-4d92-4f7a-a5c1-8b27e9d4f610
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2189: the saved ERD layouts, kept in the model (provisa/api/admin/erd_layouts_router.py).

import { serverMessage, requestFailed } from "../i18n/serverMessage";
import type { ErdOptions } from "../components/erd/useErdOptions";

const API_BASE = import.meta.env.VITE_API_BASE || "";

export interface SavedLayoutName {
  name: string;
  updatedBy: string | null;
  updatedAt: string;
}

/** A domain the layout shows: named by its focus, collapsed, and its box (centre and size). */
export interface DomainPlace {
  domainId: string;
  selected: boolean;
  collapsed: boolean;
  x: number | null;
  y: number | null;
  w: number | null;
  h: number | null;
}

/** A table the layout holds, by id; no position when its domain was collapsed at the save. */
export interface TablePlace {
  tableId: number;
  selected: boolean;
  x: number | null;
  y: number | null;
}

/** REQ-2459: an entity the layout holds, by name: named by its focus, expanded to its tables, and
 * its box (centre, and its size while expanded). */
export interface EntityPlace {
  name: string;
  selected: boolean;
  expanded: boolean;
  x: number | null;
  y: number | null;
  w: number | null;
  h: number | null;
}

export interface LayoutArrangement {
  options: ErdOptions;
  domains: DomainPlace[];
  tables: TablePlace[];
  entities: EntityPlace[];
}

/** REQ-2425: an ERD as it was left, a diagram favorite's state (favorites_router.py, `ErdState`): a
 * layout's arrangement and the page's settings around it. */
export interface ErdDiagramState extends LayoutArrangement {
  /** The tables the page held and did not draw (filtered out, a domain not shown), and whether the
   * focus names them: they are not new since the save. */
  notDrawn: { tableId: number; selected: boolean }[];
  /** The ERD's own filter. */
  filter: string;
  /** The side panel open, by the item it shows; null for none. */
  panel: { kind: "table" | "relationship" | "entity"; id: string } | null;
  showWithdrawn: boolean;
  includeParameterized: boolean;
  /** The domains ticked in the top bar. */
  tickedDomains: string[];
}

export interface SavedLayout extends LayoutArrangement {
  name: string;
  updatedBy: string | null;
  updatedAt: string;
}

async function call<T>(
  op: string,
  path: string,
  method: "GET" | "PUT" | "DELETE" = "GET",
  body?: unknown,
): Promise<T> {
  const resp = await fetch(`${API_BASE}${path}`, {
    method,
    headers: body === undefined ? {} : { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!resp.ok) {
    const body = await resp.json().catch(() => ({ detail: resp.statusText }));
    throw new Error(serverMessage(body, requestFailed(op, resp.status)));
  }
  return resp.json() as Promise<T>;
}

const layoutPath = (name: string) => `/admin/erd-layouts/${encodeURIComponent(name)}`;

export const fetchErdLayouts = () =>
  call<{ layouts: SavedLayoutName[] }>("fetchErdLayouts", "/admin/erd-layouts");

export const fetchErdLayout = (name: string) =>
  call<SavedLayout>("fetchErdLayout", layoutPath(name));

export const saveErdLayout = (name: string, arrangement: LayoutArrangement) =>
  call<SavedLayout>("saveErdLayout", layoutPath(name), "PUT", arrangement);

export const deleteErdLayout = (name: string) =>
  call<{ deleted: string }>("deleteErdLayout", layoutPath(name), "DELETE");
