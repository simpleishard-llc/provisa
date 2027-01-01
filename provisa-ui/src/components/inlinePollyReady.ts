// Copyright (c) 2026 Kenneth Stott
// Canary: 8b2d6f17-4c93-4e0a-a5d1-7f3e9c2b6a48
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2436: whether inline Polly is offered, and the statement an answer offers to write.

import { usePolly, type InlineAnchor } from "../context/pollyState";

/** Whether inline Polly is offered: her model is configured (REQ-1804), as read for who holds the
 *  chat right (InlinePollyStatus). */
export function useInlinePollyReady(): boolean {
  return usePolly().configured === true;
}

/** An inline box anchored under an element, while it is on the page. */
export function elementAnchor(el: HTMLElement): InlineAnchor {
  return { rect: () => (el.isConnected ? el.getBoundingClientRect() : null) };
}

export const BOX_WIDTH = 420;
const GAP = 4;
const EDGE = 8;

/** Where a box of `height` is drawn: under its anchor, over it when there is no room under it, and
 *  always within the window. */
export function placeUnder(r: { left: number; top: number; bottom: number }, height: number) {
  const left = Math.max(EDGE, Math.min(r.left, window.innerWidth - BOX_WIDTH - EDGE));
  const lowest = window.innerHeight - EDGE - height;
  const below = r.bottom + GAP;
  const over = r.top - GAP - height;
  const top = below > lowest && over > EDGE ? over : below;
  return { top: Math.max(EDGE, Math.min(top, lowest)), left };
}

/** The last fenced code block of `text`, or null when it has none. */
export function lastCodeBlock(text: string): string | null {
  const blocks = [...text.matchAll(/```[^\n`]*\n([\s\S]*?)```/g)];
  if (blocks.length === 0) return null;
  return blocks[blocks.length - 1][1].replace(/\n$/, "");
}
