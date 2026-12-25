// Copyright (c) 2026 Kenneth Stott
// Canary: 9ef5d2fe-7788-4784-a32f-328b95980d4d
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2459: the control on a box that stands for several nodes (an entity's, for its tables): it
// expands the box to them and collapses it again, and is never the click that opens the box's
// detail. A button over the canvas on the box's right edge, so the keyboard reaches it too.

import { useEffect, useRef, type MutableRefObject } from "react";
import { useTranslation } from "react-i18next";
import { UnstyledButton } from "@mantine/core";
import type { CyInstance } from "../graph/cytoscape-types";

/** A box that expands: its node while collapsed, or its group while expanded. */
export interface GraphBox {
  id: string;
  name: string;
  expanded: boolean;
}

/** The button's side, and how far down a tall box it stands. */
const SIDE = 16;
const DOWN = 24;
/** A box drawn lower than this has no room for its button. */
const LEAST_HEIGHT = 10;

export function BoxToggles({
  cyRef,
  boxes,
  drawnAt,
  onToggle,
}: {
  cyRef: MutableRefObject<CyInstance | null>;
  boxes: readonly GraphBox[];
  /** Bumped by each draw: the boxes are measured again. */
  drawnAt: number;
  onToggle: (id: string) => void;
}) {
  const { t } = useTranslation();
  const buttons = useRef(new Map<string, HTMLButtonElement>());

  // Placed by style, not by state: the buttons follow every step of a pan, a zoom and a drag.
  useEffect(() => {
    const cy = cyRef.current as unknown as {
      on(e: string, fn: () => void): void;
      on(e: string, selector: string, fn: () => void): void;
      off(e: string, fn: () => void): void;
      off(e: string, selector: string, fn: () => void): void;
      getElementById(id: string): {
        empty(): boolean;
        renderedBoundingBox(o: object): { x1: number; x2: number; y1: number; h: number };
      };
    } | null;
    if (!cy) return;
    const place = () => {
      for (const [id, button] of buttons.current) {
        const box = cy.getElementById(id);
        const bb = box.empty() ? null : box.renderedBoundingBox({ includeLabels: false });
        const room = bb !== null && bb.h >= LEAST_HEIGHT;
        button.style.display = room ? "" : "none";
        if (!room) continue;
        button.style.left = `${bb.x2 - SIDE / 2}px`;
        button.style.top = `${bb.y1 + Math.min(bb.h / 2, DOWN) - SIDE / 2}px`;
      }
    };
    place();
    cy.on("pan zoom resize", place);
    cy.on("position", "node", place);
    return () => {
      cy.off("pan zoom resize", place);
      cy.off("position", "node", place);
    };
  }, [cyRef, boxes, drawnAt]);

  return (
    <>
      {boxes.map((b) => {
        const label = t(b.expanded ? "provisaGraph.collapseBox" : "provisaGraph.expandBox", {
          name: b.name,
        });
        return (
          <UnstyledButton
            key={b.id}
            ref={(el) => {
              if (el) buttons.current.set(b.id, el);
              else buttons.current.delete(b.id);
            }}
            className="pg-box-toggle"
            aria-label={label}
            aria-expanded={b.expanded}
            onClick={() => onToggle(b.id)}
            data-testid={`graph-box-toggle-${b.id}`}
          >
            {b.expanded ? "\u2212" : "+"}
          </UnstyledButton>
        );
      })}
    </>
  );
}
