// Copyright (c) 2026 Kenneth Stott
// Canary: 6e1c9b48-3f27-4a05-b8d6-91a4e2c7f350
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2425: the signed-in person's pins, kept on the server (provisa/api/admin/pins_router.py), so
// they follow the person to any machine and browser.

import { serverMessage, requestFailed } from "../i18n/serverMessage";

const API_BASE = import.meta.env.VITE_API_BASE || "";

export type PinKind = "query" | "view" | "metric" | "report";
export type PinLanguage = "sql" | "graphql" | "cypher" | "sparql";

/** What a pin keeps: a query with its language, or a view, metric or report by its id. */
export type PinTarget =
  | { kind: "query"; language: PinLanguage; text: string }
  | { kind: "view" | "metric" | "report"; objectId: string };

export interface Pin {
  id: number;
  kind: PinKind;
  label: string;
  language: PinLanguage | null;
  text: string | null;
  objectId: string | null;
  createdAt: string;
  /** Whether the person can open it now: a pin grants nothing. */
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

export const fetchPins = () => call<{ pins: Pin[] }>("fetchPins", "/admin/pins");

export const createPin = (label: string, target: PinTarget) =>
  call<Pin>("createPin", "/admin/pins", "POST", { label, ...target });

export const renamePin = (id: number, label: string) =>
  call<Pin>("renamePin", `/admin/pins/${id}`, "PATCH", { label });

export const deletePin = (id: number) =>
  call<{ deleted: number }>("deletePin", `/admin/pins/${id}`, "DELETE");
