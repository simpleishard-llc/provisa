// Copyright (c) 2026 Kenneth Stott
// Canary: d9e35f17-82a4-4c6b-b0f3-71c5a8e2946d
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2239: an ERD line's card stays inside the canvas and off the line it describes, wherever on
// the line the pointer is.

import { describe, expect, it } from "vitest";
import { askedPlace, lineTipPlacement, type At, type Box } from "../tipPlacement";

const CANVAS: Box = { left: 200, top: 100, right: 1000, bottom: 700 };
const SIZE = { width: 340, height: 220 };
const NOTHING = { boxes: [], lines: [] };
const GAP = 8;
/** The arrow points at the anchor from this far in from the card's corner, as the page draws it. */
const ARROW = 10;

/** The box a card covers in `place` beside `at`, worked out here on its own. */
function cardBox(at: At, place: string): Box {
  const [side, align] = place.split("-");
  const start = (p: number, length: number) =>
    align === "start" ? p - ARROW : align === "end" ? p + ARROW - length : p - length / 2;
  const beside = side === "left" || side === "right";
  const left = beside
    ? side === "right"
      ? at.x + GAP
      : at.x - GAP - SIZE.width
    : start(at.x, SIZE.width);
  const top = beside
    ? start(at.y, SIZE.height)
    : side === "bottom"
      ? at.y + GAP
      : at.y - GAP - SIZE.height;
  return { left, top, right: left + SIZE.width, bottom: top + SIZE.height };
}

/** Points a pixel apart along `path`. */
const points = (path: At[]): At[] =>
  path.slice(1).flatMap((b, i) => {
    const a = path[i];
    const n = Math.ceil(Math.hypot(b.x - a.x, b.y - a.y));
    return Array.from({ length: n + 1 }, (_, k) => ({
      x: a.x + ((b.x - a.x) * k) / n,
      y: a.y + ((b.y - a.y) * k) / n,
    }));
  });

const LINES: Record<string, At[]> = {
  horizontal: [
    { x: 220, y: 400 },
    { x: 980, y: 400 },
  ],
  vertical: [
    { x: 600, y: 110 },
    { x: 600, y: 690 },
  ],
  "diagonal, corner to corner": [
    { x: 210, y: 110 },
    { x: 990, y: 690 },
  ],
  "45 degree": [
    { x: 330, y: 690 },
    { x: 900, y: 120 },
  ],
  "right-angled": [
    { x: 230, y: 130 },
    { x: 600, y: 130 },
    { x: 600, y: 670 },
    { x: 970, y: 670 },
  ],
  "past the canvas": [
    { x: 0, y: 650 },
    { x: 1300, y: 600 },
  ],
};

describe("a line's card", () => {
  it.each(Object.entries(LINES))("of a %s line is in the canvas and off the line", (_, path) => {
    const inCanvas = points(path).filter((p) => p.x > 205 && p.x < 995 && p.y > 105 && p.y < 695);
    for (const pointer of inCanvas.filter((_p, i) => i % 7 === 0)) {
      const found = lineTipPlacement(pointer, path, SIZE, NOTHING, CANVAS);
      expect(found, JSON.stringify(pointer)).not.toBeNull();
      const card = cardBox(found!.at, found!.place);
      expect(card.left).toBeGreaterThanOrEqual(CANVAS.left);
      expect(card.top).toBeGreaterThanOrEqual(CANVAS.top);
      expect(card.right).toBeLessThanOrEqual(CANVAS.right);
      expect(card.bottom).toBeLessThanOrEqual(CANVAS.bottom);
      const under = points(path).filter(
        (p) => p.x > card.left && p.x < card.right && p.y > card.top && p.y < card.bottom,
      );
      expect(under, JSON.stringify({ pointer, found })).toEqual([]);
    }
  });

  it("is beside the pointer where there is room", () => {
    const at = { x: 600, y: 400 };
    expect(lineTipPlacement(at, LINES.horizontal, SIZE, NOTHING, CANVAS)?.at).toEqual(at);
  });

  it("has no place in a canvas smaller than itself", () => {
    const small = { left: 200, top: 100, right: 400, bottom: 300 };
    expect(lineTipPlacement({ x: 300, y: 200 }, LINES.horizontal, SIZE, NOTHING, small)).toBeNull();
  });
});

describe("a place in a page read right to left", () => {
  it("is asked for mirrored, as the tooltip mirrors it back", () => {
    expect(askedPlace("right-start", "rtl")).toBe("left-start");
    expect(askedPlace("left", "rtl")).toBe("right");
    expect(askedPlace("bottom-start", "rtl")).toBe("bottom-end");
    expect(askedPlace("top", "rtl")).toBe("top");
    expect(askedPlace("bottom-start", "ltr")).toBe("bottom-start");
  });
});
