// Copyright (c) 2026 Kenneth Stott
// Canary: 5c2e8a17-3d94-4b6f-a0e1-9f7b2d4c6e38
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2432: Polly hints, a sparkle and not a toast. When the reader does by hand something Polly
// could do for them, her button sparkles once; its tooltip and a polite live region say what she
// can do here, and choosing the button opens her with that request offered, not sent.
//
// The store is module-level (read with useSyncExternalStore), so the places a trigger fires — a
// results grid, the Ask page — report to it without a provider above them.

import { useSyncExternalStore } from "react";
import { fetchMcpChatStatus } from "../api/mcpChat";
import { getStored, getStoredJson, setStored } from "../lib/browserStorage";
import { uiActionsRunning } from "../mcp/uiActions";
import {
  POLLY_HINTS_ASKED_KEY,
  POLLY_HINTS_OFF_KEY,
  POLLY_HINTS_SHOWN_KEY,
} from "../lib/pollyHintKeys";

/**
 * REQ-2432: THE list of moments a hint is offered at. A new trigger is added here only. `tip` is
 * the one sentence the button's tooltip shows and the live region announces; `request` is what
 * Polly is opened with, offered as a suggestion.
 */
export const POLLY_HINT_TRIGGERS = [
  // The reader sets column filters or a sort by hand twice on one result.
  {
    id: "reshape-by-hand",
    tip: "chatPanel.hint.reshape.tip",
    request: "chatPanel.hint.reshape.request",
  },
  // The reader starts filtering a result that is a sample or partial.
  {
    id: "filter-sample",
    tip: "chatPanel.hint.filterSample.tip",
    request: "chatPanel.hint.filterSample.request",
  },
  // The reader asks Ask in plain English for a similar question again.
  {
    id: "ask-again",
    tip: "chatPanel.hint.askAgain.tip",
    request: "chatPanel.hint.askAgain.request",
  },
] as const;

export type PollyHintTrigger = (typeof POLLY_HINT_TRIGGERS)[number];
export type PollyHintId = PollyHintTrigger["id"];

/** A hint shown now: its trigger and the values its sentences are filled with. */
export interface LiveHint {
  trigger: PollyHintTrigger;
  values: Record<string, string>;
}

const OFF_KEY = POLLY_HINTS_OFF_KEY;
const SHOWN_KEY = POLLY_HINTS_SHOWN_KEY;
const ASKED_KEY = POLLY_HINTS_ASKED_KEY;
/** Saved for the browser, not per org: it is the person's preference. */
const PREF = { global: true } as const;
/** Kept for this tab's session: "at most once per session". */
const SESSION = { global: true, session: true } as const;

let live: LiveHint | null = null;
// True while Polly's closed launcher is on screen: no button, no hint, and never while she is open.
let launcherShown = false;
// Bumped whenever the hints in hand end (the reader left the page): an offer still waiting on the
// status check when that happens names results no longer on screen, so it is dropped.
let generation = 0;
const listeners = new Set<() => void>();

function emit(): void {
  for (const l of listeners) l();
}

function subscribe(l: () => void): () => void {
  listeners.add(l);
  return () => listeners.delete(l);
}

function shownIds(): PollyHintId[] {
  return getStoredJson<PollyHintId[]>(SHOWN_KEY, SESSION) ?? [];
}

/** REQ-2432: the user setting that turns every Polly hint off. */
export function pollyHintsOff(): boolean {
  return getStored(OFF_KEY, PREF) === "true";
}

export function setPollyHintsOff(off: boolean): void {
  setStored(OFF_KEY, off ? "true" : "false", PREF);
  if (off) live = null;
  emit();
}

export function usePollyHintsOff(): boolean {
  return useSyncExternalStore(subscribe, pollyHintsOff);
}

/** The launcher reports whether it is on screen (Polly closed) or not (Polly open). */
export function setPollyLauncherShown(shown: boolean): void {
  launcherShown = shown;
  if (!shown && live !== null) {
    live = null;
    emit();
  }
}

function canOffer(id: PollyHintId): boolean {
  return launcherShown && !pollyHintsOff() && !shownIds().includes(id);
}

/**
 * REQ-2432: a trigger fired. The hint shows if hints are on, Polly is closed, this hint has not
 * shown this session, and her model is configured (REQ-1804).
 */
export async function offerPollyHint(
  id: PollyHintId,
  values: Record<string, string> = {},
): Promise<void> {
  if (!canOffer(id)) return;
  const asked = generation;
  let configured: boolean;
  try {
    configured = (await fetchMcpChatStatus()).configured;
  } catch (e) {
    // REQ-2432: a hint is never shown when her model is not configured; a status check that fails
    // leaves that unknown, so no hint is shown. The failure is logged, not hidden.
    console.error("Polly hint: the chat status check failed", e);
    return;
  }
  // Re-checked: Polly may have opened, or hints been turned off, while the status was fetched.
  // Re-checked too: the reader may have left the page whose results the hint names.
  if (!configured || !canOffer(id) || generation !== asked) return;
  const trigger = POLLY_HINT_TRIGGERS.find((t) => t.id === id)!;
  setStored(SHOWN_KEY, JSON.stringify([...shownIds(), id]), SESSION);
  live = { trigger, values };
  emit();
}

export function usePollyHint(): LiveHint | null {
  return useSyncExternalStore(subscribe, () => live);
}

/** The hint ends: Polly opened, or the reader left the page whose results it names. */
export function clearPollyHint(): void {
  generation++;
  if (live === null) return;
  live = null;
  emit();
}

// ---- Trigger: a similar question asked again on Ask ----------------------------------------

function bigrams(text: string): string[] {
  // Characters, not words: Japanese and Chinese questions have no spaces between words.
  const s = text
    .toLowerCase()
    .replace(/[\s\p{P}]+/gu, " ")
    .trim();
  const out: string[] = [];
  for (let i = 0; i < s.length - 1; i++) out.push(s.slice(i, i + 2));
  return out;
}

/** Dice similarity of two questions' character pairs, 0..1. */
export function questionSimilarity(a: string, b: string): number {
  const x = bigrams(a);
  const y = bigrams(b);
  if (x.length === 0 || y.length === 0)
    return a.trim().toLowerCase() === b.trim().toLowerCase() ? 1 : 0;
  const counts = new Map<string, number>();
  for (const g of x) counts.set(g, (counts.get(g) ?? 0) + 1);
  let shared = 0;
  for (const g of y) {
    const n = counts.get(g) ?? 0;
    if (n > 0) {
      shared++;
      counts.set(g, n - 1);
    }
  }
  return (2 * shared) / (x.length + y.length);
}

/** At or above this, a question counts as asked again. */
export const SIMILAR_QUESTION = 0.6;

/** REQ-2432: Ask was asked `question`; a similar one asked before this session offers the hint. */
export function askedInPlainEnglish(question: string): void {
  const asked = getStoredJson<string[]>(ASKED_KEY, SESSION) ?? [];
  const again = asked.some((q) => questionSimilarity(q, question) >= SIMILAR_QUESTION);
  setStored(ASKED_KEY, JSON.stringify([...asked, question]), SESSION);
  if (again) void offerPollyHint("ask-again", { question });
}

// ---- Trigger: filters and sorts set by hand on one result --------------------------------------

/** What a reader just did to a result by hand: a column's filter, or a sort. */
export type ReshapeAct = { kind: "filter" | "sort"; column: string };

/**
 * REQ-2432: counts one result's reshaping acts. Typing into one column's filter is one act however
 * many keys it takes; a sort click is one act each. Two acts offer the reshape hint; the first
 * filter on a sample or partial result offers the sample hint.
 */
export class ReshapeCounter {
  private acts = 0;
  private last: ReshapeAct | null = null;
  private filtered = false;

  /** `rowsPartial`: the result's rows are a sample or partial (the grid drawing them says). */
  act(act: ReshapeAct, rowsPartial: boolean): void {
    // A press made by Polly's or the tour's steps is not the reader's own.
    if (uiActionsRunning()) return;
    const repeat =
      act.kind === "filter" && this.last?.kind === "filter" && this.last.column === act.column;
    this.last = act;
    if (act.kind === "filter" && !this.filtered) {
      this.filtered = true;
      if (rowsPartial) void offerPollyHint("filter-sample");
    }
    if (repeat) return;
    this.acts++;
    if (this.acts === 2) void offerPollyHint("reshape-by-hand");
  }
}

/** Test seam: forget the live hint and launcher state between tests (storage is reset there). */
export function resetPollyHintsForTest(): void {
  live = null;
  generation = 0;
  launcherShown = false;
  emit();
}
