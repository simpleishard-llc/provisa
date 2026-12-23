// Copyright (c) 2026 Kenneth Stott
// Canary: 7bdb074e-eb85-4438-b821-07cd54fe709a
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2457: a question put to the person is answered by the person. Every confirmation of the app
// carries CONFIRMATION_ATTR (ModalLayout's `confirmation`, DestructiveConfirmButton, and the chat's
// own forms), and the one runner of Polly's steps (mcp/uiActions.ts) reads it here.

import { inPolly } from "./pollyLayer";

/** On a confirmation: "dialog" for one that is open over the screen, "closed" for one that is not
 *  (its last frames may still be drawn), "control" for a button that confirms where it stands. */
export const CONFIRMATION_ATTR = "data-confirmation";

/** Whether the screen is asking the person something now. */
export function personIsAsked(): boolean {
  return document.querySelector(`[${CONFIRMATION_ATTR}="dialog"]`) !== null;
}

/** Whether `el` is the person's alone: a confirmation's, or part of Polly's own panel, where the
 *  person answers her. */
export function isPersonsOwn(el: Element): boolean {
  return inPolly(el) || el.closest(`[${CONFIRMATION_ATTR}]`) !== null;
}
