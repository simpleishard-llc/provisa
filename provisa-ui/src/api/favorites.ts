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

const API_BASE = import.meta.env.VITE_API_BASE || "";

export type FavoriteKind = "query" | "view" | "metric" | "report";
export type FavoriteLanguage = "sql" | "graphql" | "cypher" | "sparql";

/** What a favorite keeps: a query with its language, or a view, metric or report by its id. */
export type FavoriteTarget =
  | { kind: "query"; language: FavoriteLanguage; text: string }
  | { kind: "view" | "metric" | "report"; objectId: string };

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

/** Keep `target` under `label`. `copiedFrom` is the id this browser kept it under before the server
 *  did: the server keeps one favorite per such id, however often it is sent. */
export const createFavorite = (label: string, target: FavoriteTarget, copiedFrom?: string) =>
  call<Favorite>("createFavorite", "/admin/favorites", "POST", { label, ...target, copiedFrom });

export const renameFavorite = (id: number, label: string) =>
  call<Favorite>("renameFavorite", `/admin/favorites/${id}`, "PATCH", { label });

export const deleteFavorite = (id: number) =>
  call<{ deleted: number }>("deleteFavorite", `/admin/favorites/${id}`, "DELETE");
