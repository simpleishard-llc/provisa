// Copyright (c) 2026 SimpleIsHard LLC
// Canary: b24faef2-54d9-47db-8d14-e8488b6269b7
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// Context Health's card reads: each card's value, read again when the navbar's domains change.

import { useCallback, useEffect, useState } from "react";
import { useViewDomains } from "../../lib/viewDomains";

/** A read a card shows: loading, its value, or the server's refusal in words. */
export type Read<T> =
  { state: "loading" } | { state: "ready"; value: T } | { state: "failed"; error: string };

const message = (e: unknown) => (e instanceof Error ? e.message : String(e));

/** ``load``'s result, read again whenever ``seq`` changes: loading until the read for this
 * ``seq`` is in. */
export function useRead<T>(load: () => Promise<T>, seq = 0): Read<T> {
  const [held, setHeld] = useState<{ seq: number; read: Read<T> } | null>(null);
  useEffect(() => {
    let live = true;
    load().then(
      (value) => live && setHeld({ seq, read: { state: "ready", value } }),
      (e: unknown) => live && setHeld({ seq, read: { state: "failed", error: message(e) } }),
    );
    return () => {
      live = false;
    };
  }, [load, seq]);
  return held === null || held.seq !== seq ? { state: "loading" } : held.read;
}

/** REQ-2259 (amended 2026-12-04): ``load`` of the navbar's narrowing (useViewDomains; null for
 * none), read again whenever the narrowing or ``seq`` changes: every card counts only the selected
 * domains, and clearing the filter counts everything the role reads. */
export function useViewRead<T>(
  load: (within: ReadonlySet<string> | null) => Promise<T>,
  seq = 0,
): Read<T> {
  const within = useViewDomains();
  const bound = useCallback(() => load(within), [load, within]);
  return useRead(bound, seq);
}
