// Copyright (c) 2026 Kenneth Stott
// Canary: e7b8dd02-9157-4b28-b1c9-dcee25dc907d
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2436: the inline box of a query longer than its editor stands at the editor's view, not at the
// query's end below it, and no box is drawn off the window.

import { describe, expect, it } from "vitest";
import type { EditorView } from "@codemirror/view";
import type { TFunction } from "i18next";
import { placeUnder } from "../../../components/inlinePollyReady";
import { editorAsk, SQL_LANGUAGE } from "../inlinePollySql";

const TOP = 310;
const BOTTOM = 515;

/** An editor seen from TOP to BOTTOM, its text's end at `end`; null, that end is not drawn. */
function boxFor(end: { left: number; top: number; bottom: number } | null) {
  const seen = { left: 320, top: TOP, bottom: BOTTOM };
  const box = { getBoundingClientRect: () => seen, isConnected: true };
  const view = {
    state: {
      selection: { main: { empty: true } },
      doc: { length: 9, sliceString: () => "SELECT 1" },
    },
    dom: box,
    scrollDOM: box,
    coordsAtPos: () => end,
  } as unknown as EditorView;
  return editorAsk(
    view,
    SQL_LANGUAGE,
    ((key: string) => key) as unknown as TFunction,
  ).anchor.rect();
}

describe("where the inline box stands", () => {
  it("is under the end of the query while that is in view", () => {
    expect(boxFor({ left: 400, top: 340, bottom: 355 })).toEqual({
      left: 400,
      top: 340,
      bottom: 355,
    });
  });

  it("is at the view's edge when the end is scrolled past it, either way", () => {
    expect(boxFor({ left: 400, top: 900, bottom: 915 })).toEqual({
      left: 400,
      top: BOTTOM,
      bottom: BOTTOM,
    });
    expect(boxFor({ left: 400, top: 20, bottom: 35 })).toEqual({
      left: 400,
      top: TOP,
      bottom: TOP,
    });
  });

  it("is under the editor when the end is not drawn at all", () => {
    expect(boxFor(null)).toMatchObject({ top: TOP, bottom: BOTTOM });
  });

  it("never leaves the window", () => {
    const height = 200;
    const lowest = window.innerHeight - 8 - height;
    expect(placeUnder({ left: 0, top: 5000, bottom: 5015 }, height).top).toBeLessThanOrEqual(
      lowest,
    );
    // No room under it or over it: as low as it fits.
    const tall = window.innerHeight - 100;
    expect(placeUnder({ left: 0, top: 50, bottom: 300 }, tall).top).toBe(92);
    expect(placeUnder({ left: 0, top: -400, bottom: -380 }, height).top).toBe(8);
  });
});
