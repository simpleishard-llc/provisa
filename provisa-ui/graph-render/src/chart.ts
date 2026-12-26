// Copyright (c) 2026 Kenneth Stott
// Canary: c9b935e7-cd05-4a9b-b1d4-8b375d09b259
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// Rows drawn as the UI's chart draws them (REQ-2478): a bar for each row, named by its category and
// followed by its value, in the page's colours on white. Bars, cells and how many rows are shown
// are the page's own (pages/nl/bars.ts).

import { createCanvas, type CanvasRenderingContext2D } from "canvas";
import { TOP_LIMIT, barsOf, formatCell } from "../../src/pages/nl/bars";
import { BRAND, SCALES } from "../../src/theme/palette";

export interface ChartRequest {
  rows: { category: unknown; measure: number | null }[];
  category: string;
  measure: string;
}

const WIDTH = 800;
const PAD = 24;
const ROW = 28;
const BAR = 16;
const GAP = 12;
const NAMES = 220;
const VALUES = 120;
/** Drawn at twice its size, for a sharp picture on a dense screen. */
const SCALE = 2;
const FONT = "13px sans-serif";

/** `text` as it fits `width`, cut with an ellipsis where it does not. */
function fitted(ctx: CanvasRenderingContext2D, text: string, width: number): string {
  if (ctx.measureText(text).width <= width) return text;
  const kept = [...text];
  while (kept.length > 0 && ctx.measureText(`${kept.join("")}…`).width > width) kept.pop();
  return `${kept.join("")}…`;
}

export function drawChart({ rows, category, measure }: ChartRequest): Buffer {
  const shown = rows.slice(0, TOP_LIMIT);
  const bars = barsOf(shown.map((r) => r.measure));
  const head = PAD + 24;
  const more = rows.length > shown.length;
  const height = head + ROW * (shown.length + (more ? 1 : 0)) + PAD;
  const canvas = createCanvas(WIDTH * SCALE, height * SCALE);
  const ctx = canvas.getContext("2d");
  ctx.scale(SCALE, SCALE);
  ctx.fillStyle = "#ffffff";
  ctx.fillRect(0, 0, WIDTH, height);
  ctx.textBaseline = "middle";
  const text = SCALES.dark[7];
  const track = { x: PAD + NAMES + GAP, width: WIDTH - 2 * PAD - NAMES - VALUES - 2 * GAP };

  ctx.fillStyle = text;
  ctx.font = "bold 14px sans-serif";
  ctx.fillText(fitted(ctx, `${measure} by ${category}`, WIDTH - 2 * PAD), PAD, PAD + 4);
  ctx.font = FONT;
  shown.forEach((row, i) => {
    const middle = head + ROW * i + ROW / 2;
    ctx.fillStyle = text;
    ctx.textAlign = "left";
    ctx.fillText(fitted(ctx, formatCell(row.category), NAMES), PAD, middle);
    ctx.textAlign = "right";
    ctx.fillText(fitted(ctx, formatCell(row.measure), VALUES), WIDTH - PAD, middle);
    const bar = bars[i];
    if (bar === null) return;
    ctx.fillStyle = BRAND[6];
    ctx.fillRect(
      track.x + (track.width * bar.start) / 100,
      middle - BAR / 2,
      (track.width * bar.length) / 100,
      BAR,
    );
  });
  if (more) {
    ctx.fillStyle = SCALES.gray[6];
    ctx.textAlign = "left";
    ctx.fillText(
      `The first ${shown.length} of ${rows.length} rows`,
      PAD,
      head + ROW * shown.length + ROW / 2,
    );
  }
  return canvas.toBuffer("image/png");
}
