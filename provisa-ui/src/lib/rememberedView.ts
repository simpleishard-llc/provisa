// Copyright (c) 2026 Kenneth Stott
// Canary: 0c9f1baf-d3f0-4d9b-9b76-ac473ffbfe5a
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2239: a diagram's page remembers the view its reader left it in (the zoom and the place), per
// viewer in this browser, as a list page remembers its open detail (REQ-2260). One view is kept for
// a page, with what was drawn in it: another drawing (a filter, a changed model) is not shown in it.

import { getStoredJson, removeStored, setStored, storageScope, viewer } from "./browserStorage";

/** How long a view stands still before it is saved, in ms. */
export const VIEW_SAVE_MS = 400;

interface Kept<V> {
  of: number;
  view: V;
}

export interface RememberedView<V> {
  /** The view kept of the drawing ``of``; null with none, or one of another drawing. */
  read: (of: number) => V | null;
  write: (of: number, view: V) => void;
  forget: () => void;
}

/** What is remembered as ``name`` for the viewer and the scope bound now. */
export function rememberedView<V>(name: string): RememberedView<V> {
  const key = `graph.view.${viewer()}.${name}`;
  const scope = storageScope();
  // A view is saved as its page goes, which a change of organization makes it do: the keys are the
  // next organization's by then, and the view is not.
  const bound = () => {
    const now = storageScope();
    return now?.controlPlaneId === scope?.controlPlaneId && now?.orgId === scope?.orgId;
  };
  return {
    read: (of) => {
      const kept = getStoredJson<Kept<V>>(key);
      return kept !== null && kept.of === of ? kept.view : null;
    },
    write: (of, view) => {
      if (bound()) setStored(key, JSON.stringify({ of, view } satisfies Kept<V>));
    },
    forget: () => removeStored(key),
  };
}
