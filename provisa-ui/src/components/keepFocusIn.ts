// Copyright (c) 2026 SimpleIsHard LLC
// Canary: 34ed7da0-5720-40e3-b868-1a8a37652313
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// A card drawn at the end of the page is out of the tab order of what opened it. Tab past the card's
// last link, or back past its first, gives the focus to its opener first, so the browser moves on
// from there as if the card stood beside it.

import type { KeyboardEvent } from "react";

const TABBABLE = 'a[href], button:not([disabled]), [tabindex="0"]';

/** For a card's Tab press: whether it leaves the card, in which case ``opener`` now has focus. */
export function tabLeaves(
  e: KeyboardEvent<HTMLElement>,
  opener: { focus: () => void } | null,
): boolean {
  if (e.key !== "Tab") return false;
  const stops = [...e.currentTarget.querySelectorAll<HTMLElement>(TABBABLE)];
  const at = document.activeElement;
  const edge = e.shiftKey ? stops[0] : stops[stops.length - 1];
  // The card itself holds the focus until the first Tab: forward goes into it, back leaves it.
  if (edge !== undefined && at !== edge && !(e.shiftKey && at === e.currentTarget)) return false;
  opener?.focus();
  return true;
}
