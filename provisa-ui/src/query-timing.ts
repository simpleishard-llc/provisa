// Copyright (c) 2026 Kenneth Stott
// Canary: 8b49140a-b141-4c0b-a75f-2fb5328b8744
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.

/** Shared timing state between createProvisaFetch and ResponseTableOverlay. */

/** REQ-2441: the server's own time for a request, in its four phases, as its answer's
 *  `extensions.timings` carries them. */
export interface ServerTimings {
  prep_ms: number;
  query_ms: number;
  audit_ms: number;
  stats_ms: number;
}

/** A run's time: the browser's round trip, and the server's phases when it answered a document
 *  (an error the server raised carries none). */
export interface QueryTiming {
  roundTripMs: number;
  server: ServerTimings | null;
}

export let lastQueryTiming: QueryTiming | null = null;

type Listener = (timing: QueryTiming | null) => void;
const listeners: Set<Listener> = new Set();

export function subscribeQueryTiming(fn: Listener): () => void {
  listeners.add(fn);
  return () => listeners.delete(fn);
}

export function setLastQueryTiming(timing: QueryTiming | null): void {
  lastQueryTiming = timing;
  listeners.forEach((fn) => fn(timing));
}

const PHASES = ["prep_ms", "query_ms", "audit_ms", "stats_ms"] as const;

/** The server's phase timings of an answered document. A document without all four is the
 *  server's bug (REQ-2441), raised here rather than shown as a partial time. */
export function serverTimingsOf(document: unknown): ServerTimings {
  const timings = (document as { extensions?: { timings?: Record<string, unknown> } })?.extensions
    ?.timings;
  const missing = PHASES.filter((phase) => typeof timings?.[phase] !== "number");
  if (!timings || missing.length > 0) {
    throw new Error(`The server's answer has no ${missing.join(", ")} timing (REQ-2441).`);
  }
  return timings as unknown as ServerTimings;
}
