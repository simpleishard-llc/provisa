// Copyright (c) 2026 Kenneth Stott
// Canary: 2f8d4b17-6a3e-4c95-b0d1-7e5a9c3f2b48
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277 rule 14: the command palette's object search, GET /admin/names. The server answers the
// objects of the model store the caller may read whose names hold the text, best match first.

import { requestFailed, serverMessage } from "../i18n/serverMessage";

const API_BASE = import.meta.env.VITE_API_BASE || "";

/** The kinds of object the search names (name_search_router.KINDS). */
export type NamedKind =
  "source" | "table" | "view" | "term" | "metric" | "product" | "document" | "role" | "tag";

export interface NamedObject {
  kind: NamedKind;
  id: string;
  name: string;
  /** What tells two objects of one name apart: a table's domain, a source's type. */
  detail: string | null;
}

/** The objects whose names hold `q`, best match first, at most `limit`. */
export async function searchNames(
  q: string,
  signal?: AbortSignal,
  limit = 20,
): Promise<NamedObject[]> {
  const params = new URLSearchParams({ q, limit: String(limit) });
  const resp = await fetch(`${API_BASE}/admin/names?${params.toString()}`, { signal });
  if (!resp.ok) {
    const body = await resp.json().catch(() => ({ detail: resp.statusText }));
    throw new Error(serverMessage(body, requestFailed("searchNames", resp.status)));
  }
  const body = (await resp.json()) as { results: NamedObject[] };
  return body.results;
}
