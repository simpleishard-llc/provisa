// Copyright (c) 2026 Kenneth Stott
// Canary: b07d5c19-3e82-4a6f-9d14-c58e2f7a6031
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2425 (amended 2026-12-23): the graph page kept its favorites in the browser before the server
// did. They are copied once, on the first visit: each leaves the browser only when the server has
// it, so one whose copy fails stays and is sent on the next visit, and the server keeps one per
// browser id, so a second tab or a lost answer doubles none.

import { fetchFavorites } from "../../api/favorites";
import { keepFavorite } from "../../hooks/useFavorites";
import { getStoredJson, removeStored, setStored, storageKey } from "../../lib/browserStorage";
import { settingKey, type GraphLanguage } from "./graph-persistence";

type BrowserFavorite = { id: string; query: string; label: string; ts: number };

const copying = new Map<string, Promise<void>>();

/** Take `gone` out of what the browser holds now, which another tab may have changed since. */
function forget(key: string, gone: string): void {
  const left = (getStoredJson<BrowserFavorite[]>(key) ?? []).filter((f) => f.id !== gone);
  if (left.length === 0) removeStored(key);
  else setStored(key, JSON.stringify(left));
}

async function copyAll(key: string, language: GraphLanguage): Promise<void> {
  const stored = getStoredJson<BrowserFavorite[]>(key);
  if (stored === null) return;
  if (stored.length === 0) {
    removeStored(key);
    return;
  }
  const { favorites } = await fetchFavorites();
  const kept = new Set(favorites.filter((f) => f.language === language).map((f) => f.text));
  const failures: unknown[] = [];
  for (const { id, query, label } of [...stored].sort((a, b) => a.ts - b.ts)) {
    // The star once took an empty editor: such an entry holds no query, and nothing to copy.
    if (query.trim() !== "" && !kept.has(query)) {
      try {
        await keepFavorite(label, { kind: "query", language, text: query }, id);
      } catch (e) {
        failures.push(e);
        continue;
      }
    }
    forget(key, id);
  }
  if (failures.length > 0) throw failures[0];
}

/** Copy the favorites this browser holds for `language` to the server. Rejects with the first
 *  refusal, after every other favorite was tried. Calls made while a copy runs share it. */
export function copyBrowserFavorites(language: GraphLanguage): Promise<void> {
  const key = settingKey(language, "favorites");
  const at = storageKey(key);
  let copy = copying.get(at);
  if (copy === undefined) {
    copy = copyAll(key, language).finally(() => copying.delete(at));
    copying.set(at, copy);
  }
  return copy;
}
