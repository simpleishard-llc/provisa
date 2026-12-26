// Copyright (c) 2026 Kenneth Stott
// Canary: 8f82caa0-6292-4859-84af-c3b0688338e7
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// A list's filter chip, or a page's view (the Schema Explorer's SDL or ERD), remembered per viewer
// in browser storage so the page reopens as it was left. A per-viewer convenience, so every storage
// access is wrapped: a private window or blocked site data must never break the page, it just does
// not remember. A list's search box remembers
// itself (components/admin/FilterInput). Several choices at once (a metric's Group by, REQ-1319)
// are useRememberedChoices.

import { useCallback, useState } from "react";
import { getStored, getStoredJson, removeStored, setStored } from "../lib/browserStorage";

/** What ``read`` finds saved under ``key``, read again when the key changes, and its setter, which
 * saves ``write`` of it. */
function useRemembered<V>(
  key: string,
  read: (key: string) => V,
  write: (value: V) => string,
): [V, (value: V) => void] {
  const [held, setHeld] = useState(() => ({ key, value: read(key) }));
  let current = held;
  if (held.key !== key) {
    // Read while rendering, so one key's choice is never drawn as another's.
    current = { key, value: read(key) };
    setHeld(current);
  }
  const remember = useCallback(
    (value: V) => {
      setHeld({ key, value });
      try {
        setStored(key, write(value));
      } catch {
        // Blocked storage: the choice holds while the page is open and is not kept.
      }
    },
    [key, write],
  );
  return [current.value, remember];
}

function readChoice<T extends string>(key: string, choices: readonly T[]): T | null {
  try {
    const saved = getStored(key);
    if (saved === null) return null;
    if (choices.includes(saved as T)) return saved as T;
    // A choice the list no longer offers is dropped.
    removeStored(key);
    return null;
  } catch {
    return null;
  }
}

const asSaved = <T extends string>(choice: T): string => choice;

/** The choice among ``choices`` and its setter, which remembers it; ``initial`` with none saved. */
export function useRememberedChoice<T extends string>(
  key: string,
  choices: readonly T[],
  initial: T,
): [T, (choice: T) => void] {
  return useRemembered<T>(key, (at) => readChoice(at, choices) ?? initial, asSaved);
}

function readChoices(key: string): string[] {
  const saved = getStoredJson<unknown>(key);
  // Nothing saved is nothing chosen, and so is a value that is no list: what the browser holds
  // can never crash the page (lib/browserStorage).
  return Array.isArray(saved) ? saved : [];
}

/** The choices among ``choices``, none to begin with, and their setter, which remembers them, an
 * emptied list included. One not offered now is left out and stays saved until the next change, so
 * it is back when it is offered again (another role's list may be shorter). */
export function useRememberedChoices(
  key: string,
  choices: readonly string[],
): [string[], (chosen: string[]) => void] {
  const [saved, remember] = useRemembered<string[]>(key, readChoices, JSON.stringify);
  return [saved.filter((choice) => choices.includes(choice)), remember];
}
