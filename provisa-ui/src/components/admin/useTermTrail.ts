// Copyright (c) 2026 Kenneth Stott
// Canary: a2eb3095-e243-48e2-8e14-3e39d36e22e9
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277 (amended 2026-12-23): the terms followed from one to the next in the Ontology page's
// panel. A related term clicked opens in the panel, and the panel leads back to the one it was
// clicked on. The address stays what decides the term shown: Back and Forward, or a link, move
// along the trail or off it, and the way back is always from the term shown.

import { useCallback, useState } from "react";

interface Followed {
  from: { id: number; name: string };
  to: number;
}

export interface TermTrail {
  /** The term the one shown was followed from; null when it was not followed from another. */
  before: { id: number; name: string } | null;
  /** Opens a related term from the one shown. */
  follow: (termId: number) => void;
  /** Shows `before` again. */
  back: () => void;
  clear: () => void;
}

export function useTermTrail(
  shown: { id: number; name: string } | null,
  open: (termId: number) => void,
): TermTrail {
  const [trail, setTrail] = useState<Followed[]>([]);
  const id = shown?.id;
  const name = shown?.name;
  const at = id === undefined ? -1 : trail.findLastIndex((step) => step.to === id);
  const before = at < 0 ? null : trail[at].from;

  const follow = useCallback(
    (termId: number) => {
      if (id !== undefined && name !== undefined) {
        setTrail((steps) => [
          ...steps.slice(0, steps.findLastIndex((step) => step.to === id) + 1),
          { from: { id, name }, to: termId },
        ]);
      }
      open(termId);
    },
    [id, name, open],
  );
  const back = () => {
    if (before === null) return;
    setTrail(trail.slice(0, at));
    open(before.id);
  };
  const clear = useCallback(() => setTrail([]), []);
  return { before, follow, back, clear };
}
