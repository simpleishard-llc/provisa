// Copyright (c) 2026 Kenneth Stott
// Canary: 0e4b8a8e-7c51-4f4e-9c39-5b1d6e2f7a13
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2282 (SEARCH STREAMS BY DATABASE): a search as the Search page shows it while its sources
// answer. Each source's results are added to the end of the one list as they arrive, all of them, so
// no row shown moves (SCORE IS A COLUMN); those that arrive while the reader is using the page are
// added once the reader is quiet (ADDED ONLY WHEN THE READER IS QUIET). Cancel keeps what has
// arrived and names the sources that had not answered as not searched, and closing the request
// stops their statements.

import { useCallback, useEffect, useRef, useState } from "react";
import {
  SearchCut,
  streamSearch,
  type Correction,
  type NotSearched,
  type SearchAsk,
  type SearchHit,
  type SearchSource,
} from "../../api/searchText";

/** REQ-2282 (ADDED ONLY WHEN THE READER IS QUIET): how long the reader must have left the page
 *  alone before results are added to a list already shown. */
const QUIET_MS = 1000;

/** Why a source was not searched: the reader cancelled, or the answer ended before it did. */
export type UnfinishedReason = "cancelled" | "ended";

export interface UnfinishedSource {
  source: SearchSource;
  reason: UnfinishedReason;
}

export interface StreamedSearch {
  /** The results shown, in the order they were added. */
  hits: SearchHit[];
  /** Results have arrived that are added once the reader is quiet. */
  adding: boolean;
  /** To be told of everything the reader does on the page: scrolls, clicks, types, hovers, selects. */
  onActivity: () => void;
  /** The columns not searched, with the server's reasons. */
  notSearched: NotSearched[];
  /** The words of the question searched for as names close to them as well (REQ-2282). */
  corrected: Correction[];
  /** The sources that never answered. */
  unfinished: UnfinishedSource[];
  /** The sources still searching; null before the search has said which it searches. */
  running: SearchSource[] | null;
  state: "searching" | "done" | "cancelled" | "failed";
  /** The failure's words; for an answer that ended early, `ended`. */
  error?: string | { ended: true };
  cancel: () => void;
}

interface Held {
  of: string;
  hits: SearchHit[];
  /** Arrived, and added to `hits` once the reader is quiet. */
  arrived: SearchHit[];
  notSearched: NotSearched[];
  corrected: Correction[];
  unfinished: UnfinishedSource[];
  running: SearchSource[] | null;
  state: StreamedSearch["state"];
  error?: StreamedSearch["error"];
}

const fresh = (of: string): Held => ({
  of,
  hits: [],
  arrived: [],
  notSearched: [],
  corrected: [],
  unfinished: [],
  running: null,
  state: "searching",
});

/** `h` with the sources still running named as not searched, for `reason`. */
const unanswered = (h: Held, reason: UnfinishedReason): Held => ({
  ...h,
  unfinished: [...h.unfinished, ...(h.running ?? []).map((source) => ({ source, reason }))],
  running: [],
});

/** The search `ask` as `role`, run again whenever `of` (naming all of the search) changes; none
 *  while `of` is null. */
export function useStreamedSearch(
  of: string | null,
  ask: SearchAsk | null,
  role: string | null,
): StreamedSearch | null {
  const [held, setHeld] = useState<Held | null>(null);
  const stop = useRef<AbortController | null>(null);

  useEffect(() => {
    if (of === null || ask === null || role === null) return;
    const controller = new AbortController();
    stop.current = controller;
    // A search's first message replaces what an earlier search held.
    const update = (change: (h: Held) => Held) =>
      setHeld((h) =>
        controller.signal.aborted ? h : change(h === null || h.of !== of ? fresh(of) : h),
      );
    streamSearch(ask, role, controller.signal, (message) => {
      switch (message.type) {
        case "start":
          update((h) => ({
            ...h,
            running: message.sources,
            notSearched: [...h.notSearched, ...message.answer.notSearched],
            // The server says which words it corrected before any source answers.
            corrected: message.answer.corrected,
          }));
          return;
        case "source":
          update((h) => {
            // Nothing shown yet: there is no list the reader could be using.
            const first = h.hits.length === 0;
            return {
              ...h,
              hits: first ? message.answer.hits : h.hits,
              arrived: first ? h.arrived : [...h.arrived, ...message.answer.hits],
              notSearched: [...h.notSearched, ...message.answer.notSearched],
              running: message.remaining,
            };
          });
          return;
        case "done":
          update((h) => ({ ...h, running: [], state: "done" }));
          return;
        case "error":
          update((h) => ({ ...unanswered(h, "ended"), state: "failed", error: message.message }));
          return;
      }
    }).catch((e: unknown) => {
      if (controller.signal.aborted) return;
      const ended = e instanceof SearchCut;
      update((h) => ({
        ...unanswered(h, "ended"),
        state: "failed",
        error: ended ? { ended: true } : e instanceof Error ? e.message : String(e),
      }));
    });
    return () => controller.abort();
    // eslint-disable-next-line react-hooks/exhaustive-deps -- `of` names all that `ask` and `role` say
  }, [of]);

  const cancel = useCallback(() => {
    const controller = stop.current;
    if (of === null || controller === null || controller.signal.aborted) return;
    setHeld((h) => {
      const now = h === null || h.of !== of ? fresh(of) : h;
      return now.state !== "searching"
        ? now
        : { ...unanswered(now, "cancelled"), state: "cancelled" };
    });
    controller.abort();
  }, [of]);

  const lastActivity = useRef(-Infinity);
  const onActivity = useCallback(() => {
    lastActivity.current = performance.now();
  }, []);
  const adding = held !== null && held.arrived.length > 0;
  // Whatever has become of the search: what arrived before it was cancelled or failed is added too.
  useEffect(() => {
    if (!adding) return;
    let timer: ReturnType<typeof setTimeout>;
    const wait = () => {
      const left = lastActivity.current + QUIET_MS - performance.now();
      timer = setTimeout(
        () => {
          if (performance.now() - lastActivity.current < QUIET_MS) wait();
          else
            setHeld((h) =>
              h === null ? h : { ...h, hits: [...h.hits, ...h.arrived], arrived: [] },
            );
        },
        Math.max(0, left),
      );
    };
    wait();
    return () => clearTimeout(timer);
  }, [adding]);

  if (of === null) return null;
  // Asked, and not answered at all yet.
  const now = held === null || held.of !== of ? fresh(of) : held;
  return {
    hits: now.hits,
    adding: now.arrived.length > 0,
    onActivity,
    notSearched: now.notSearched,
    corrected: now.corrected,
    unfinished: now.unfinished,
    running: now.running,
    state: now.state,
    error: now.error,
    cancel,
  };
}
