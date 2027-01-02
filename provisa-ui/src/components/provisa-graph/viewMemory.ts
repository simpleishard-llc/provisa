// Copyright (c) 2026 Kenneth Stott
// Canary: ffc491d4-bc2e-4fe4-b759-d60ce58c6f09
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2239: a page's diagram opens on the whole of it, as the fit control shows it, and comes back
// in the view its reader left: the zoom and the point of the diagram at the canvas's centre.

import type { CyInstance } from "../graph/cytoscape-types";
import { rememberedView, VIEW_SAVE_MS } from "../../lib/rememberedView";
import { stableHash } from "../../lib/stableHash";
import { fitWhole, keepView, viewMode, type Size } from "./viewport";
import type { graphElements } from "./model";
import type { StandPlaces } from "./places";

/** A view as it is kept. */
interface GraphView {
  /** The whole diagram, by the fit control; null, the reader's own zoom and place. */
  at: { zoom: number; x: number; y: number } | null;
  /** The things the view's focus named then: the view was chosen with them marked. */
  focused: string[];
}

/** What is drawn, as a number: the nodes and their sizes, the lines, and where a saved layout
 * stands them. */
export function drawingOf(
  elements: ReturnType<typeof graphElements>,
  places: StandPlaces | null,
  showOrphans: boolean,
): number {
  const parts = elements.map(({ data }) =>
    [data.id, data.parent, data.lane, data.source, data.target, data.w, data.h].join("\u0001"),
  );
  return stableHash(JSON.stringify([parts.sort(), places, showOrphans]));
}

const same = (a: string[], b: string[]) => a.length === b.length && a.every((id) => b.includes(id));

/** Whether any node is drawn inside the canvas. */
function shows(cy: CyInstance, size: Size): boolean {
  let any = false;
  cy.nodes().forEach((n) => {
    const b = n.renderedBoundingBox({});
    if (b.x2 > 0 && b.y2 > 0 && b.x1 < size.width && b.y1 < size.height) any = true;
  });
  return any;
}

export interface ViewMemory {
  /** Whether the view stands as it was kept with ``ids`` focused, so that marking them again does
   * not move it. Anything else focused, or nothing, ends it. */
  holds: (ids: string[]) => boolean;
  /** The fit control was used. */
  fitted: () => void;
  /** The canvas is going: what was not yet saved is. */
  end: () => void;
}

/** Forget the view kept as ``name`` (Reset view). */
export const forgetView = (name: string): void => rememberedView(name).forget();

/** Opens ``cy``, just placed, in the view kept of this drawing, or whole; and keeps the view from
 * then on. ``restored``: whether it is a view kept. */
export function openRemembered(
  cy: CyInstance,
  name: string,
  now: { drawing: () => number; size: () => Size; focused: () => string[] },
  padding: number,
): { memory: ViewMemory; restored: boolean } {
  const store = rememberedView<GraphView>(name);
  const kept = store.read(now.drawing());
  // The fit first: it lets the zoom go as low as shows the whole diagram.
  fitWhole(cy, padding);
  let restored = kept !== null;
  if (kept?.at) {
    const { zoom, x, y } = kept.at;
    const size = now.size();
    cy.zoom(zoom);
    const z = cy.zoom();
    cy.pan({ x: size.width / 2 - x * z, y: size.height / 2 - y * z });
    if (shows(cy, size)) keepView(cy);
    else {
      restored = false;
      fitWhole(cy, padding);
    }
  }
  let held = restored && kept !== null ? kept.focused : null;
  let timer: ReturnType<typeof setTimeout> | null = null;
  const stop = () => {
    if (timer !== null) clearTimeout(timer);
    timer = null;
  };
  const save = () => {
    stop();
    // Only a view the reader made: one fitted as it opened opens the same way again.
    if (viewMode(cy).kind !== "kept") return;
    const size = now.size();
    const zoom = cy.zoom();
    const pan = cy.pan();
    const at = {
      zoom,
      x: (size.width / 2 - pan.x) / zoom,
      y: (size.height / 2 - pan.y) / zoom,
    };
    store.write(now.drawing(), { at, focused: now.focused() });
  };
  cy.on("viewport", () => {
    stop();
    timer = setTimeout(save, VIEW_SAVE_MS);
  });
  return {
    restored,
    memory: {
      holds: (ids) => {
        if (held !== null && ids.length > 0 && same(ids, held)) return true;
        held = null;
        return false;
      },
      fitted: () => {
        stop();
        store.write(now.drawing(), { at: null, focused: now.focused() });
      },
      end: () => {
        if (timer !== null) save();
      },
    },
  };
}
