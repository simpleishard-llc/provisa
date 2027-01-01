// Copyright (c) 2026 Kenneth Stott
// Canary: bf43b0a1-bc19-43f7-a11e-fdc0fe81d75a
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// Says when a graph's places changed: once it is drawn, and once whatever moves in it has stopped.

import { useEffect, type RefObject } from "react";
import type { Core } from "cytoscape";
import type { CyInstance } from "../graph/cytoscape-types";

/** How long nothing has moved when the places are said to have changed. */
const STILL_MS = 150;

/** `placedRef` holds the graph once its layout has ended, and `drawnAt` is bumped by each. */
export function usePlacesChanged(
  placedRef: RefObject<Core | null>,
  drawnAt: number,
  onPlaces: (() => void) | undefined,
): void {
  useEffect(() => {
    const cy = placedRef.current as unknown as CyInstance | null;
    if (cy === null || onPlaces === undefined) return;
    let still = setTimeout(onPlaces, 0);
    const moved = () => {
      clearTimeout(still);
      still = setTimeout(onPlaces, STILL_MS);
    };
    cy.on("position", moved);
    return () => {
      clearTimeout(still);
      cy.off("position", moved);
    };
  }, [placedRef, drawnAt, onPlaces]);
}
