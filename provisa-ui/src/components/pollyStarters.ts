// Copyright (c) 2026 Kenneth Stott
// Canary: 2f7c9e14-6b3a-4d58-a0e2-8c1d5f9b7a36
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import type { Screen } from "../mcp/screenState";

/** REQ-1806 / REQ-2435: at most this many starter suggestions, each numbered. */
export const MAX_STARTERS = 6;

// REQ-1806: the general list, shown where nothing on screen calls for more and filling the rest
// otherwise — picked to showcase distinct real capabilities (catalog search, subscription sources,
// page awareness, the Data Profiler REQ-1934, fakes REQ-1494), plus one that's just for
// personality. Keys under chatPanel.suggestion in the i18n catalogs; the question sent is the text
// shown.
const GENERAL_KEYS = ["name", "page", "sources", "inflation", "profile", "fakes"] as const;

/** REQ-2435: each list page, by route, with the question about its list (chatPanel.listSuggestion).
 * Polly answers each through the admin API the page itself reads (REQ-2114). */
export const LIST_PAGE_QUESTIONS: Readonly<Record<string, string>> = {
  "/sources": "sources",
  "/tables": "tables",
  "/relationships": "relationships",
  "/views": "views",
  "/metrics": "metrics",
  "/data-products": "dataProducts",
  "/commands": "commands",
  "/team": "team",
  "/security/roles": "roles",
  "/security/rls": "rls",
  "/context/glossary": "glossary",
  "/context/metrics": "metrics",
  "/context/entities": "entities",
  "/context/tags": "tags",
  "/context/classification": "classification",
  "/context/documents": "documents",
  "/context/sync": "sync",
  "/admin/requests": "requests",
};

/**
 * REQ-2435: the i18n keys of Polly's starter suggestions, chosen from what read_screen reads of the
 * screen at `route`: a result grid on screen first (Filter or sort these results), then a query
 * editor holding text (Explain this query), then the list page's question, then the general list,
 * at most MAX_STARTERS.
 */
export function starterKeys(route: string, glance: Pick<Screen, "editor" | "results">): string[] {
  const keys: string[] = [];
  if (glance.results.length > 0) keys.push("chatPanel.screenSuggestion.filterSort");
  if (glance.editor !== null && glance.editor.text.trim() !== "") {
    keys.push("chatPanel.screenSuggestion.explainQuery");
  }
  const list = LIST_PAGE_QUESTIONS[route];
  if (list !== undefined) keys.push(`chatPanel.listSuggestion.${list}`);
  keys.push(...GENERAL_KEYS.map((k) => `chatPanel.suggestion.${k}`));
  return keys.slice(0, MAX_STARTERS);
}
