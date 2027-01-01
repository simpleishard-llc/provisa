// Copyright (c) 2026 Kenneth Stott
// Canary: e0d9a55c-5091-49e6-8307-e614e4d7ebc9
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { useEffect, useRef, useState } from "react";
import { useLocation, useNavigate } from "react-router-dom";
import { FAVORITE_OPENED } from "./useOpenedFavorite";

/**
 * Handle the value a page is handed as router state (a query to open, a method to select).
 *
 * The handler runs for every navigation that carries a payload, keyed on the history entry
 * (`location.key`), so a payload sent to the page the user is already on is handled without a
 * remount — Polly's `navigate` tool does exactly that. Once handled, the payload is removed from
 * the history entry, so a refresh does not hand it over a second time.
 *
 * A page reads its payload only through this hook: anything derived from `location.state` in
 * render would vanish when the entry is cleared, so the handler copies what the page keeps into
 * its own state.
 */
export function useNavPayload<T>(handler: (payload: T) => void): void {
  const location = useLocation();
  const navigate = useNavigate();
  const handled = useRef<string | null>(null);
  const latest = useRef(handler);
  // The id of the last hand-off taken, told to its sender once the page shows what it did with it.
  const [taken, setTaken] = useState<string | null>(null);

  useEffect(() => {
    latest.current = handler;
  });

  useEffect(() => {
    if (taken === null) return;
    window.dispatchEvent(new CustomEvent<string>(HANDOFF_TAKEN, { detail: taken }));
  }, [taken]);

  useEffect(() => {
    if (location.state == null || handled.current === location.key) return;
    // A press in Favorites (REQ-2425) is not the page's: what opens the favorite reads it, perhaps
    // only once the page has loaded, and clears it then (useOpenedFavorite).
    if (FAVORITE_OPENED in location.state) return;
    handled.current = location.key;
    // The payload is cleared first, so a handler that writes the URL itself (REQ-2241: a panel it
    // opens) is the last word and not overwritten by the clearing.
    const state = location.state as Record<string, unknown>;
    const { [HANDOFF_ID]: id, ...rest } = state;
    // The page is handed its payload without the id, which is the sender's alone.
    const payload = (id === undefined ? state : rest) as T;
    navigate(`${location.pathname}${location.search}${location.hash}`, {
      replace: true,
      state: null,
    });
    latest.current(payload);
    // Committed with what the handler set, so the sender hears of it once the page shows that.
    if (typeof id === "string") setTaken(id);
  }, [location.key, location.state, location.pathname, location.search, location.hash, navigate]);
}

/** The router-state key a hand-off names itself by, so its sender learns when the page took it. */
export const HANDOFF_ID = "handoffId";
const HANDOFF_TAKEN = "provisa:handoff-taken";

/**
 * Resolve once the page handed the hand-off `id` has taken it: its handler has run and the page
 * shows what that did (REQ-2010: a tour step's statement, a new tab in place of the one before).
 * Listen before navigating. Rejects after `timeoutMs`, or when `signal` aborts.
 */
export function handoffTaken(id: string, timeoutMs: number, signal: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    const stop = () => {
      window.removeEventListener(HANDOFF_TAKEN, onTaken);
      clearTimeout(timer);
      signal.removeEventListener("abort", onAbort);
    };
    const onTaken = (event: Event) => {
      if ((event as CustomEvent<string>).detail !== id) return;
      stop();
      resolve();
    };
    const onAbort = () => {
      stop();
      reject(new Error(`Tour: wait for hand-off ${id} to be taken abandoned`));
    };
    const timer = setTimeout(() => {
      stop();
      reject(new Error(`Tour: hand-off ${id} not taken by its page after ${timeoutMs}ms`));
    }, timeoutMs);
    window.addEventListener(HANDOFF_TAKEN, onTaken);
    signal.addEventListener("abort", onAbort, { once: true });
  });
}
