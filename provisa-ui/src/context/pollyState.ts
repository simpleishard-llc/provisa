// Copyright (c) 2026 Kenneth Stott
// Canary: a809aa9a-aac1-4b82-9425-86273c6fbcb1
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { createContext, useContext } from "react";

// REQ-1945: Polly's open/closed state and the one handler that opens it, shared by its launcher
// button and the product tour so the tour opens it through the same path a user does.
export interface PollyState {
  open: boolean;
  /** True while the LLM-configured check (REQ-1804) behind the launcher is in flight. */
  checkingConfig: boolean;
  /** Why Polly cannot open (REQ-1804), or null. Shown by the launcher as an explanatory modal. */
  unconfiguredReason: string | null;
  setUnconfiguredReason: (reason: string | null) => void;
  /** The launcher's handler: checks configuration, then opens the panel. */
  openPolly: () => Promise<void>;
  closePolly: () => void;
  /**
   * REQ-2012: open the panel on a question and its stored answer, shown as an exchange. Nothing is
   * sent, so no configured model is needed. A tour step's question.
   */
  showExchange: (exchange: PollyExchange) => void;
  /** The exchange last handed to showExchange, numbered so a second showing of it is its own. */
  shownExchange: { id: number; exchange: PollyExchange } | null;
  /**
   * REQ-2436: whether Polly's model is configured (REQ-1804), read only for who holds the chat
   * right (InlinePollyStatus); null until read. An inline Polly entry is shown only when true.
   */
  configured: boolean | null;
  setConfigured: (configured: boolean) => void;
  /** REQ-2436: open an inline Polly box anchored where the reader works. One at a time. */
  askInline: (ask: InlineAskRequest) => void;
  /** The inline box open now, or null. */
  inlineAsk: InlineAsk | null;
  closeInline: () => void;
}

/** REQ-2436: one request a box offers: sent at once, or put in its request box to finish. */
export interface InlineAction {
  label: string;
  testId: string;
  /** Sent as it is. */
  prompt?: string;
  /** Put in the request box, for the reader to finish and send. */
  prefill?: string;
}

/** REQ-2436: where an editor ask's answer goes, on the reader's choice. Each says why it did not
 *  write (the editor no longer holds what was asked about), or null once written. */
export interface InlineApply {
  replace: (text: string) => string | null;
  insertBelow: (text: string) => string | null;
}

/** REQ-2436: where an inline box stands, read as the page moves: the box goes under it. Null once
 *  the spot is gone from the page (its tab or page changed): the box then closes. */
export interface InlineAnchor {
  rect: () => { left: number; top: number; bottom: number } | null;
}

/** REQ-2436: what a page asks an inline box for. */
export interface InlineAskRequest {
  /** Where the box is anchored. */
  anchor: InlineAnchor;
  /** Where focus goes back to when the box closes. */
  returnFocus: () => void;
  /** Offered as buttons. */
  actions: InlineAction[];
  /** The prompt a typed request is sent as. */
  typed: (request: string) => string;
  /** For an ask from an editor or an error: where an answer's statement may go. */
  apply?: InlineApply;
  /** True for an ask whose answer changes nothing on the screen until the reader chooses. */
  holdScreen: boolean;
}

export interface InlineAsk extends InlineAskRequest {
  id: number;
}

export interface PollyExchange {
  question: string;
  answer: string;
}

export const PollyContext = createContext<PollyState | null>(null);

export function usePolly(): PollyState {
  const ctx = useContext(PollyContext);
  if (!ctx) throw new Error("usePolly must be used within PollyProvider");
  return ctx;
}
