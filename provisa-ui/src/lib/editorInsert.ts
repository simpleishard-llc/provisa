// Copyright (c) 2026 Kenneth Stott
// Canary: 8b2e6f04-31c7-4d9a-b5e8-7a0c2d4f9e13
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2433: how to insert text at the cursor of each query editor that is mounted, keyed by the
// route that shows it, so a Polly answer can put its query straight into the editor on screen. An
// insert puts the text in and never runs it. Kept apart from what read_screen reports
// (screenState.ts), which is data only.

import { useEffect, useSyncExternalStore } from "react";

type Insert = (text: string) => void;

const inserts = new Map<string, Insert>();
const listeners = new Set<() => void>();

function changed(): void {
  for (const listener of listeners) listener();
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

/** Publish how to insert at the cursor of the editor `route` shows, while the caller is mounted. */
export function useEditorInsert(route: string, insert: Insert): void {
  useEffect(() => {
    inserts.set(route, insert);
    changed();
    return () => {
      if (inserts.get(route) === insert) {
        inserts.delete(route);
        changed();
      }
    };
  }, [route, insert]);
}

/** How to insert at the cursor of the editor `route` shows; null while none is mounted. */
export function useEditorInserter(route: string): Insert | null {
  return useSyncExternalStore(subscribe, () => inserts.get(route) ?? null);
}
