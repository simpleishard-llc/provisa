// Copyright (c) 2026 Kenneth Stott
// Canary: f572f0bd-8e40-4402-bb51-3e2c8835d351
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import type { CyInstance } from "../graph/cytoscape-types";

type Pt = { x: number; y: number };

// Returns the set of node IDs that have at least one edge (any kind).
// True orphans (no edges) are excluded from fCoSE and placed in a grid instead.
export function nodesWithEdges(cy: CyInstance): Set<string> {
  const ids = new Set<string>();
  cy.edges(".pg-edge").forEach((e) => {
    ids.add(e.data("source") as string);
    ids.add(e.data("target") as string);
  });
  return ids;
}

type Box = { x1: number; y1: number; x2: number; y2: number };

/** The clear space kept round every top-level box. */
const BOX_GAP = 60;

/** A box of the diagram's top level: a group (a domain, an entity expanded to its tables), one
 * collapsed, or a node in no group (REQ-2459: an entity's box is a domain's peer). */
interface TopBox {
  id: string;
  bb: Box;
  /** Moves it whole: a group by its members, so what is inside it keeps its places. */
  move(dx: number, dy: number): void;
}

function topBoxes(cy: CyInstance): TopBox[] {
  type Placed = { position(): Pt; position(p: Pt): void };
  const boxes: TopBox[] = [];
  cy.nodes(":orphan").forEach((n) => {
    const bb = (n as unknown as { boundingBox(o: object): Box }).boundingBox({
      includeLabels: true,
    });
    const shift = (node: unknown, dx: number, dy: number) => {
      const p = (node as Placed).position();
      (node as Placed).position({ x: p.x + dx, y: p.y + dy });
    };
    boxes.push({
      id: n.id(),
      bb,
      move(dx, dy) {
        const held = n.children();
        if (held.empty()) shift(n, dx, dy);
        else held.forEach((child) => shift(child, dx, dy));
      },
    });
  });
  return boxes;
}

// Push overlapping top-level boxes apart so they don't visually overlap: the "right/bottom" one of
// each pair moves. Must be called after every node has been positioned (including the orphan grid).
export function resolveBoxOverlaps(cy: CyInstance): void {
  const MAX_ITER = 20;
  const boxes = topBoxes(cy);
  for (let iter = 0; iter < MAX_ITER; iter++) {
    let moved = false;
    for (let i = 0; i < boxes.length; i++) {
      for (let j = i + 1; j < boxes.length; j++) {
        const a = boxes[i].bb;
        const b = boxes[j].bb;
        const overlapX = Math.min(a.x2, b.x2) - Math.max(a.x1, b.x1) + BOX_GAP;
        const overlapY = Math.min(a.y2, b.y2) - Math.max(a.y1, b.y1) + BOX_GAP;
        // Boxes packed at the gap are not nearer than it for a rounding error.
        if (overlapX <= 1e-6 || overlapY <= 1e-6) continue;

        // Push j away from i along the axis with the smaller overlap.
        let dx = 0,
          dy = 0;
        if (overlapX <= overlapY) {
          dx = b.x1 < a.x1 ? -overlapX : overlapX;
        } else {
          dy = b.y1 < a.y1 ? -overlapY : overlapY;
        }
        boxes[j].move(dx, dy);
        boxes[j].bb = { x1: b.x1 + dx, y1: b.y1 + dy, x2: b.x2 + dx, y2: b.y2 + dy };
        moved = true;
      }
    }
    if (!moved) break;
  }
}

export type PackBox = { id: string; w: number; h: number };

/** Shelf packing of `boxes` into rows no wider than `rowW`, tallest first; the top-left of each
 * box handed to `place`, and the packing's width and height. */
function shelf(
  boxes: PackBox[],
  rowW: number,
  pad: number,
  place?: (id: string, at: Pt) => void,
): { w: number; h: number } {
  let cursorX = 0,
    cursorY = 0,
    rowH = 0,
    w = 0;
  for (const box of boxes) {
    if (cursorX > 0 && cursorX + box.w > rowW) {
      cursorX = 0;
      cursorY += rowH + pad;
      rowH = 0;
    }
    place?.(box.id, { x: cursorX, y: cursorY });
    w = Math.max(w, cursorX + box.w);
    cursorX += box.w + pad;
    rowH = Math.max(rowH, box.h);
  }
  return { w, h: cursorY + rowH };
}

/**
 * Where each top-level box goes so that the whole is drawn as large as a pane of `aspectRatio`
 * (width / height) allows. Every row width a run of boxes can make is tried, and the packing whose
 * fit into the pane is largest wins -- a wide pane puts domains side by side, a tall one stacks
 * them. (A row width derived from the boxes' total area is the width of a packing with no gaps
 * and no ragged rows; the shelf, with both, wraps nearly every box under it and stacks them.)
 */
export function packBoxes(boxes: PackBox[], aspectRatio: number, pad: number): Map<string, Pt> {
  const ordered = [...boxes].sort((a, b) => b.h - a.h);
  const widths = new Set<number>();
  for (let i = 0; i < ordered.length; i++) {
    let run = -pad;
    for (let j = i; j < ordered.length; j++) {
      run += ordered[j].w + pad;
      widths.add(run);
    }
  }
  let best: number | null = null;
  let bestScale = 0;
  for (const rowW of [...widths].sort((a, b) => a - b)) {
    const packed = shelf(ordered, rowW, pad);
    // The scale the packing is drawn at in a pane `aspectRatio` wide and 1 high.
    const scale = Math.min(aspectRatio / packed.w, 1 / packed.h);
    if (scale > bestScale) {
      best = rowW;
      bestScale = scale;
    }
  }
  const at = new Map<string, Pt>();
  if (best !== null) shelf(ordered, best, pad, (id, p) => at.set(id, p));
  return at;
}

// Pass 2 of the two-pass layout: arrange the top-level boxes -- domains and entities alike -- to
// fill the container's aspect ratio instead of letting ELK's single flow axis stack them. Each group
// is laid out internally by ELK (pass 1); here each is translated as a rigid group (all children
// moved by the same delta), so internal table positions and edges are preserved.
export function packTopLevel(cy: CyInstance, aspectRatio: number): void {
  const boxes = topBoxes(cy);
  if (boxes.length < 2) return;
  const placements = packBoxes(
    boxes.map(({ id, bb }) => ({ id, w: bb.x2 - bb.x1, h: bb.y2 - bb.y1 })),
    aspectRatio,
    BOX_GAP,
  );
  cy.batch(() => {
    for (const box of boxes) {
      const target = placements.get(box.id) as Pt;
      const dx = target.x - box.bb.x1;
      const dy = target.y - box.bb.y1;
      if (dx !== 0 || dy !== 0) box.move(dx, dy);
    }
  });
}

// Phase 2: place isolated nodes (no cross-domain edges) in a compact grid
// below each domain's post-layout bounding box. domainBboxes must be computed
// BEFORE isolated nodes are shown (while only connected nodes are visible),
// so the bbox reflects only the connected-node region.
export function placeIsolatedGrid(
  cy: CyInstance,
  isolatedIds: Set<string>,
  domainBboxes: Map<string, { x1: number; x2: number; y2: number }>,
): void {
  const PAD = 20;
  cy.nodes(".pg-group").forEach((domain) => {
    const domainId = (domain as { id(): string }).id();
    const isolated: Array<{ id: string }> = [];
    domain.children().forEach((n) => {
      if (isolatedIds.has((n as { id(): string }).id()))
        isolated.push({ id: (n as { id(): string }).id() });
    });
    if (isolated.length === 0) return;

    // Measure actual node sizes (nodes are visible at this point).
    type NS = { w: number; h: number };
    const sizes: NS[] = isolated.map(({ id }) => {
      const n = cy.getElementById(id) as unknown as { width(): number; height(): number };
      return { w: n.width(), h: n.height() };
    });
    const cols = Math.ceil(Math.sqrt(isolated.length));
    const rows = Math.ceil(isolated.length / cols);
    const colWidths = Array.from({ length: cols }, (_, c) =>
      Math.max(...isolated.map((_, i) => (i % cols === c ? sizes[i].w : 0))),
    );
    const rowHeights = Array.from({ length: rows }, (_, r) =>
      Math.max(...isolated.map((_, i) => (Math.floor(i / cols) === r ? sizes[i].h : 0))),
    );
    const colX = colWidths.reduce<number[]>((acc, _w, i) => {
      acc.push(i === 0 ? 0 : acc[i - 1] + colWidths[i - 1] + PAD);
      return acc;
    }, []);
    const rowY = rowHeights.reduce<number[]>((acc, _h, i) => {
      acc.push(i === 0 ? 0 : acc[i - 1] + rowHeights[i - 1] + PAD);
      return acc;
    }, []);
    const totalW = colX[cols - 1] + colWidths[cols - 1];

    // Use the pre-captured connected-only bbox. If the domain had no connected
    // nodes, the grid is centred where the domain stands: placed again, it stays there.
    const dbb = domainBboxes.get(domainId);
    let gridOriginX: number, gridOriginY: number;
    if (dbb) {
      gridOriginX = (dbb.x1 + dbb.x2) / 2 - totalW / 2;
      gridOriginY = dbb.y2 + PAD * 2;
    } else {
      const dpos = (domain as unknown as { position(): Pt }).position();
      gridOriginX = dpos.x - totalW / 2;
      gridOriginY = dpos.y - (rowY[rows - 1] + rowHeights[rows - 1]) / 2;
    }

    cy.batch(() => {
      isolated.forEach(({ id }, i) => {
        const col = i % cols;
        const row = Math.floor(i / cols);
        const newPos = {
          x: gridOriginX + colX[col] + colWidths[col] / 2,
          y: gridOriginY + rowY[row] + rowHeights[row] / 2,
        };
        (cy.getElementById(id) as unknown as { position(p: Pt): void }).position(newPos);
      });
    });
  });
}

// Push connected nodes apart on each axis independently.
// Primary axis gets MIN_LABEL_GAP; secondary axis gets 0 (just clear overlap).
// Runs after re-snap so the re-snap cannot undo the push.
// Uses Math.ceil so tiny gaps always produce at least one grid step of movement.
export function enforceEdgeGaps(cy: CyInstance, gridSnap: number): void {
  type BB = { x1: number; x2: number; y1: number; y2: number };
  const MIN_LABEL_GAP = 44;
  const g = gridSnap > 0 ? gridSnap : 1;
  cy.edges(".pg-edge").forEach((edge) => {
    const s = cy.getElementById(edge.data("source") as string) as unknown as {
      position(): Pt;
      position(p: Pt): void;
      boundingBox(o: object): BB;
    };
    const t = cy.getElementById(edge.data("target") as string) as unknown as {
      position(): Pt;
      position(p: Pt): void;
      boundingBox(o: object): BB;
    };
    let sp = s.position();
    let tp = t.position();
    const sbb = s.boundingBox({});
    const tbb = t.boundingBox({});
    const xSep = tp.x > sp.x ? tbb.x1 - sbb.x2 : sbb.x1 - tbb.x2;
    const ySep = tp.y > sp.y ? tbb.y1 - sbb.y2 : sbb.y1 - tbb.y2;
    const primaryY = Math.abs(sp.x - tp.x) <= Math.abs(sp.y - tp.y);
    // Secondary axis is only pushed when there is actual 2D overlap (both seps negative).
    // This avoids splitting nodes that share a row/column but don't visually overlap.
    const has2dOverlap = xSep < 0 && ySep < 0;

    // Y axis: MIN_LABEL_GAP if primary; clear 2D overlap only on secondary.
    if (primaryY ? ySep < MIN_LABEL_GAP : has2dOverlap && ySep < 0) {
      const yNeeded = primaryY ? MIN_LABEL_GAP : 0;
      const push = Math.ceil((yNeeded - ySep) / 2 / g) * g;
      if (tp.y > sp.y) {
        s.position({ ...sp, y: sp.y - push });
        t.position({ ...tp, y: tp.y + push });
      } else {
        s.position({ ...sp, y: sp.y + push });
        t.position({ ...tp, y: tp.y - push });
      }
      sp = s.position();
      tp = t.position();
    }

    // X axis: MIN_LABEL_GAP if primary; clear 2D overlap only on secondary.
    if (!primaryY ? xSep < MIN_LABEL_GAP : has2dOverlap && xSep < 0) {
      const xNeeded = !primaryY ? MIN_LABEL_GAP : 0;
      const push = Math.ceil((xNeeded - xSep) / 2 / g) * g;
      if (tp.x > sp.x) {
        s.position({ ...sp, x: sp.x - push });
        t.position({ ...tp, x: tp.x + push });
      } else {
        s.position({ ...sp, x: sp.x + push });
        t.position({ ...tp, x: tp.x - push });
      }
    }
  });
}

/**
 * Moves tables apart so that no two tables of a domain overlap, nor come closer than `TABLE_GAP`.
 * Tables are taken top to bottom, then left to right; one that meets a table already taken moves
 * right, past it, in whole grid steps -- along its row, so ELK's layers stay rows. Each move takes
 * a table past one more of the finitely many tables already taken, so the pass ends.
 */
export function separateTables(cy: CyInstance, skip: Set<string>, gridSnap: number): void {
  type BB = { x1: number; x2: number; y1: number; y2: number };
  type Table = { node: { position(): Pt; position(p: Pt): void }; bb: BB };
  const TABLE_GAP = 14;
  const g = gridSnap > 0 ? gridSnap : 1;
  const byDomain = new Map<string, Table[]>();
  cy.nodes(".pg-node").forEach((n) => {
    if (skip.has((n as { id(): string }).id())) return;
    const domainId = n.data("parent") as string;
    const node = n as unknown as Table["node"] & { boundingBox(o: object): BB };
    const tables = byDomain.get(domainId) ?? [];
    tables.push({ node, bb: node.boundingBox({}) });
    byDomain.set(domainId, tables);
  });
  const near = (a: BB, b: BB) =>
    a.x1 < b.x2 + TABLE_GAP &&
    b.x1 < a.x2 + TABLE_GAP &&
    a.y1 < b.y2 + TABLE_GAP &&
    b.y1 < a.y2 + TABLE_GAP;
  cy.batch(() => {
    for (const tables of byDomain.values()) {
      tables.sort((a, b) => a.bb.y1 - b.bb.y1 || a.bb.x1 - b.bb.x1);
      const taken: BB[] = [];
      for (const { node, bb } of tables) {
        let dx = 0;
        for (;;) {
          const at = { ...bb, x1: bb.x1 + dx, x2: bb.x2 + dx };
          const hit = taken.find((t) => near(at, t));
          if (!hit) break;
          dx = Math.ceil((hit.x2 + TABLE_GAP - bb.x1) / g) * g;
        }
        if (dx !== 0) {
          const p = node.position();
          node.position({ x: p.x + dx, y: p.y });
        }
        taken.push({ ...bb, x1: bb.x1 + dx, x2: bb.x2 + dx });
      }
    }
  });
}

/**
 * The automatic layout after ELK: snaps to the grid, places each domain's orphans in a grid below
 * its connected tables, keeps related tables apart, separates the tables of a domain, packs the
 * top-level boxes to a pane of `aspectRatio` (width / height; none leaves them where they are), and
 * shows or hides the orphans. Returns the orphans and each domain's connected extent, which the
 * orphan toggle places against later.
 */
export function arrangeLayered(
  cy: CyInstance,
  {
    gridSnap,
    showOrphans,
    aspectRatio,
  }: { gridSnap: number; showOrphans: boolean; aspectRatio: number | null },
): {
  isolatedIds: Set<string>;
  connectedBboxes: Map<string, { x1: number; x2: number; y2: number }>;
} {
  if (gridSnap > 0) {
    const g = gridSnap;
    cy.nodes(".pg-node").forEach((n) => {
      const p = (n as { position(): { x: number; y: number } }).position();
      (n as { position(p: { x: number; y: number }): void }).position({
        x: Math.round(p.x / g) * g,
        y: Math.round(p.y / g) * g,
      });
    });
    // Align connected pairs that are within 1 grid step in x or y — eliminates
    // unnecessary bends in right-angle edge routing after fCoSE snap jitter.
    const ALIGN_THRESHOLD = g;
    cy.edges(".pg-edge").forEach((edge) => {
      const s = cy.getElementById(edge.data("source") as string) as unknown as {
        position(): Pt;
        position(p: Pt): void;
      };
      const t = cy.getElementById(edge.data("target") as string) as unknown as {
        position(): Pt;
        position(p: Pt): void;
      };
      const sp = s.position();
      const tp = t.position();
      const dx = Math.abs(sp.x - tp.x);
      const dy = Math.abs(sp.y - tp.y);
      if (dx <= ALIGN_THRESHOLD && dx < dy) {
        const ax = Math.round((sp.x + tp.x) / 2 / g) * g;
        s.position({ ...sp, x: ax });
        t.position({ ...tp, x: ax });
      } else if (dy <= ALIGN_THRESHOLD && dy < dx) {
        const ay = Math.round((sp.y + tp.y) / 2 / g) * g;
        s.position({ ...sp, y: ay });
        t.position({ ...tp, y: ay });
      }
    });
  }

  // Capture per-domain bboxes NOW — true orphans are still hidden (display:none),
  // so the compound bbox reflects only edge-connected nodes.
  const edgeConnectedNow = nodesWithEdges(cy);
  const domainBboxes = new Map<string, { x1: number; x2: number; y2: number }>();
  cy.nodes(".pg-group").forEach((domain) => {
    let hasConnected = false;
    domain.children().forEach((n) => {
      if (edgeConnectedNow.has((n as { id(): string }).id())) hasConnected = true;
    });
    if (!hasConnected) return;
    const bb = (
      domain as unknown as { boundingBox(o: object): { x1: number; x2: number; y2: number } }
    ).boundingBox({ includeLabels: false });
    domainBboxes.set((domain as { id(): string }).id(), bb);
  });

  // Phase 2: place orphan grid, then apply showOrphans visibility.
  const edgeConnected = nodesWithEdges(cy);
  const isolatedIds = new Set(
    cy
      .nodes(".pg-node")
      .filter((n) => !edgeConnected.has((n as { id(): string }).id()))
      .map((n) => (n as { id(): string }).id()),
  );
  placeIsolatedGrid(cy, isolatedIds, domainBboxes);

  // Re-snap all nodes to grid after post-processing moves.
  if (gridSnap > 0) {
    const g = gridSnap;
    cy.nodes(".pg-node").forEach((n) => {
      const p = (n as { position(): Pt }).position();
      (n as { position(p: Pt): void }).position({
        x: Math.round(p.x / g) * g,
        y: Math.round(p.y / g) * g,
      });
    });
  }

  enforceEdgeGaps(cy, gridSnap);
  // The gap pass moves each edge's two tables without regard to the tables around them, and can
  // push one onto another in its domain: separate them before the orphan grid is placed below.
  separateTables(cy, isolatedIds, gridSnap);

  // Refresh per-domain bboxes after gap enforcement moved connected nodes,
  // then re-place orphan grid so it lands below the final connected positions.
  type BBxy = { x1: number; x2: number; y2: number };
  const freshBboxes = new Map<string, BBxy>();
  cy.nodes(".pg-group").forEach((domain) => {
    let x1 = Infinity,
      x2 = -Infinity,
      y2 = -Infinity,
      hasConnected = false;
    domain.children().forEach((child) => {
      if (isolatedIds.has((child as { id(): string }).id())) return;
      const bb = (
        child as unknown as {
          boundingBox(o: object): { x1: number; x2: number; y1: number; y2: number };
        }
      ).boundingBox({});
      x1 = Math.min(x1, bb.x1);
      x2 = Math.max(x2, bb.x2);
      y2 = Math.max(y2, bb.y2);
      hasConnected = true;
    });
    if (hasConnected) freshBboxes.set((domain as { id(): string }).id(), { x1, x2, y2 });
  });
  placeIsolatedGrid(cy, isolatedIds, freshBboxes);

  // The top-level boxes, each at its full extent -- connected nodes and orphan grid -- so that the
  // orphans shown later stand over nothing. A node not displayed measures as nothing.
  cy.nodes(".pg-node").style("display", "element");
  if (aspectRatio !== null) packTopLevel(cy, aspectRatio);
  // Packing already separates them: this is for a pane with no size.
  resolveBoxOverlaps(cy);

  if (!showOrphans) {
    isolatedIds.forEach((id) => {
      (cy.getElementById(id) as unknown as { style(k: string, v: string): void }).style(
        "display",
        "none",
      );
    });
  }

  return { isolatedIds, connectedBboxes: freshBboxes };
}
