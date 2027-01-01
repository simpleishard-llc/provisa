// Copyright (c) 2026 Kenneth Stott
// Canary: 6e1c9b48-3f27-4a05-b8d6-91a4e2c7f350
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2425: the signed-in person's favorites, kept on the server
// (provisa/api/admin/favorites_router.py), so they follow the person to any machine and browser.

import { serverMessage, requestFailed } from "../i18n/serverMessage";
import type { ErdDiagramState } from "./erdLayouts";

const API_BASE = import.meta.env.VITE_API_BASE || "";

export type FavoriteKind = "query" | "view" | "metric" | "report" | "diagram";
/** The pages whose ERD a diagram favorite keeps. */
export type ErdPage = "tables" | "relationships" | "views" | "schema" | "entities";
/** The 2D or 3D graph a diagram favorite keeps: the whole ontology's, the Product map, or one term's
 *  or product's, by its node id. */
export type GraphDiagramId = "ontology" | "product-map" | `term:${string}` | `p:${string}`;
export type FavoriteLanguage = "sql" | "graphql" | "cypher" | "sparql";

/** What a favorite keeps: a query with its language, a view, metric or report by its id, or a
 *  diagram: the page whose ERD it is, or the graph, and that as it was left. */
export type FavoriteTarget =
  | { kind: "query"; language: FavoriteLanguage; text: string }
  | { kind: "view" | "metric" | "report"; objectId: string }
  | { kind: "diagram"; objectId: ErdPage; state: ErdDiagramState }
  | { kind: "diagram"; objectId: GraphDiagramId; state: GraphDiagramState };

/** A diagram on the screen: `read` answers it as it stands, and null while it is not drawn. */
export type DrawnDiagram =
  | { kind: "diagram"; objectId: ErdPage; read: () => ErdDiagramState | null }
  | { kind: "diagram"; objectId: GraphDiagramId; read: () => GraphDiagramState | null };

/** A 2D or 3D graph as it was left: a copy of everything the browser keeps for it (GraphExplorer,
 *  useGraphOptions), by the same names, and of its focus. The camera is not kept. */
export interface GraphDiagramState {
  settings: {
    preset: string;
    layers: string[];
    orphans: boolean;
    rotate: boolean;
    attraction: number;
    grid: boolean;
    layout: string;
    lateral: boolean;
    /** Null for every one, those added since too; as for the edge types. */
    domains: string[] | null;
    edgeTypes: string[] | null;
    hiddenStatuses: string[];
    tags: string[];
    sensitivities: string[];
    flat: boolean;
    depth: string;
    includeParameterized: boolean;
    includeViews: boolean;
  };
  /** The terms and products focused, by node id. */
  focus: string[];
  /** The Ontology page's search, which focuses its graph; "" for any other. */
  search: string;
  /** The domains ticked in the top bar. */
  tickedDomains: string[];
}

export const isGraphState = (
  state: ErdDiagramState | GraphDiagramState,
): state is GraphDiagramState => "settings" in state;

export interface Favorite {
  id: number;
  kind: FavoriteKind;
  label: string;
  language: FavoriteLanguage | null;
  text: string | null;
  objectId: string | null;
  createdAt: string;
  /** Whether the person can open it now: a favorite grants nothing. */
  available: boolean;
  /** The name of the view's or report's table, or the metric, while it opens; null otherwise. */
  target: string | null;
}

/** One favorite, a diagram's with its state: what the person reads of it now. */
export interface OpenedFavorite extends Favorite {
  /** Null for any other kind, and for a diagram that is unavailable. */
  state: ErdDiagramState | GraphDiagramState | null;
}

async function call<T>(
  op: string,
  path: string,
  method: "GET" | "POST" | "PATCH" | "DELETE" = "GET",
  body?: unknown,
): Promise<T> {
  const resp = await fetch(`${API_BASE}${path}`, {
    method,
    headers: body === undefined ? {} : { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!resp.ok) {
    const failed = await resp.json().catch(() => ({ detail: resp.statusText }));
    throw new Error(serverMessage(failed, requestFailed(op, resp.status)));
  }
  return resp.json() as Promise<T>;
}

export const fetchFavorites = () =>
  call<{ favorites: Favorite[] }>("fetchFavorites", "/admin/favorites");

export const fetchFavorite = (id: number) =>
  call<OpenedFavorite>("fetchFavorite", `/admin/favorites/${id}`);

/** Keep `target` under `label`. `copiedFrom` is the id this browser kept it under before the server
 *  did: the server keeps one favorite per such id, however often it is sent. */
export const createFavorite = (label: string, target: FavoriteTarget, copiedFrom?: string) =>
  call<Favorite>("createFavorite", "/admin/favorites", "POST", { label, ...target, copiedFrom });

export const renameFavorite = (id: number, label: string) =>
  call<Favorite>("renameFavorite", `/admin/favorites/${id}`, "PATCH", { label });

export const deleteFavorite = (id: number) =>
  call<{ deleted: number }>("deleteFavorite", `/admin/favorites/${id}`, "DELETE");
