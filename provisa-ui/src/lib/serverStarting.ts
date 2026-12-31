// Copyright (c) 2026 Kenneth Stott
// Canary: f85cece1-9280-4ddc-a18a-ae46afa27374
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

/**
 * REQ-1579: the front server answers for a deployment that is starting or being updated, with a 503
 * whose body names which (`front_door.coordinator_waking`, `front_door.coordinator_updating`). Past
 * the day's running hours it says so instead (`front_door.coordinator_out_of_hours`), and when the
 * deployment opens again: nothing is starting then, so nothing waits and nothing is sent again.
 *
 * The fetch interceptor (./authFetch) passes every same-origin request through {@link whenServed},
 * so no page reads that answer itself: a read waits and is sent again when the server is back, and
 * anything not known to be a read is sent once and fails with the answer's translated sentence. The
 * sentence is also shown app-wide while the server is away (components/ServerStartingBanner).
 */

import { parse } from "graphql";
import { serverMessage } from "../i18n/serverMessage";

const PROBE_PATH = "/health";
const PROBE_INTERVAL_MS = 5_000;

const STARTING_CODES: ReadonlySet<string> = new Set([
  "front_door.coordinator_waking",
  "front_door.coordinator_updating",
]);
const OUT_OF_HOURS_CODE = "front_door.coordinator_out_of_hours";

/** The front server's answer: the code the catalog words, and the sentence in English. */
export interface StartingAnswer {
  code: string;
  detail: string;
  params: Record<string, unknown>;
}

/** The answer in the reader's language. */
export function startingSentence(answer: StartingAnswer): string {
  return serverMessage(answer, answer.detail);
}

/** Whether the server comes back by itself in minutes, rather than at the time the answer says. */
export function comesBack(answer: StartingAnswer): boolean {
  return answer.code !== OUT_OF_HOURS_CODE;
}

/** A request that was not sent again: its message is the sentence. Unnamed, so a page that shows
 * `String(error)` shows the sentence alone. */
export class ServerStartingError extends Error {
  readonly code: string;

  constructor(answer: StartingAnswer) {
    super(startingSentence(answer));
    this.name = "";
    this.code = answer.code;
  }
}

/** The front server's answer in `res`, or null for any other response. `res` stays readable. */
async function startingAnswer(res: Response): Promise<StartingAnswer | null> {
  if (res.status !== 503) return null;
  let body: unknown;
  try {
    body = await res.clone().json();
  } catch {
    return null; // not a JSON body, so not this answer
  }
  const answer = body as Partial<StartingAnswer> | null;
  return typeof answer?.code === "string" &&
    (STARTING_CODES.has(answer.code) || answer.code === OUT_OF_HOURS_CODE)
    ? (answer as StartingAnswer)
    : null;
}

type Listener = (answer: StartingAnswer | null) => void;

let current: StartingAnswer | null = null;
const listeners = new Set<Listener>();
/** The wait for each origin that is away (this one, or a data node's): one probe each. */
const waits = new Map<string, Promise<void>>();
let timers = new Set<number>();
/** The origin that last said its hours are used up: its next own answer takes the notice down. */
let closedOrigin: string | null = null;

function setCurrent(answer: StartingAnswer | null): void {
  if (current?.code === answer?.code) return;
  current = answer;
  for (const listener of listeners) listener(current);
}

export function serverStarting(): StartingAnswer | null {
  return current;
}

export function subscribeServerStarting(listener: Listener): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

function pause(): Promise<void> {
  return new Promise((resolve) => {
    const timer = window.setTimeout(() => {
      timers.delete(timer);
      resolve();
    }, PROBE_INTERVAL_MS);
    timers.add(timer);
  });
}

function closed(origin: string, answer: StartingAnswer): ServerStartingError {
  closedOrigin = origin;
  setCurrent(answer);
  return new ServerStartingError(answer);
}

/** Settles when `origin`'s server itself answers /health, asked every interval; rejects when the
 * front server says its hours are used up. */
function serverBack(
  origin: string,
  answer: StartingAnswer,
  probe: typeof window.fetch,
): Promise<void> {
  setCurrent(answer);
  const waiting = waits.get(origin);
  if (waiting) return waiting;
  const wait = (async () => {
    for (;;) {
      await pause();
      let res: Response;
      try {
        res = await probe(`${origin}${PROBE_PATH}`, { cache: "no-store" });
      } catch {
        continue; // no answer at all: still away, and the next interval asks again
      }
      const still = await startingAnswer(res);
      if (still === null) break;
      if (!comesBack(still)) {
        waits.delete(origin);
        throw closed(origin, still);
      }
      setCurrent(still); // a start can become an update
    }
    waits.delete(origin);
    if (waits.size === 0) setCurrent(null);
  })();
  // The reads that wait carry the rejection; with none waiting (a write began it), nothing does.
  wait.catch(() => undefined);
  waits.set(origin, wait);
  return wait;
}

/** `wait`, or the caller's abort if that comes first. */
function unlessAborted(wait: Promise<void>, signal: AbortSignal | null): Promise<void> {
  if (signal === null) return wait;
  return new Promise((resolve, reject) => {
    const aborted = () => reject(signal.reason);
    if (signal.aborted) {
      aborted();
      return;
    }
    signal.addEventListener("abort", aborted, { once: true });
    wait.finally(() => signal.removeEventListener("abort", aborted)).then(resolve, reject);
  });
}

// What a POST asks, for the ones that only read. A POST not listed is taken as a write, and so is a
// statement not plainly a read: the cost is that the user sends it again, never that a write is
// sent twice.

/** POSTs that read whatever their body says. */
const READ_POSTS: ReadonlySet<string> = new Set([
  "/data/sql/statements",
  "/data/sql/convert",
  "/data/sql/search_text",
  "/data/nl-to-sql",
  "/data/sparql/of-cypher",
  "/data/impute-relationships",
  "/data/neo4j-export/script",
]);

const LEADING_COMMENTS = /^(?:\s+|--[^\n]*(?:\n|$)|\/\/[^\n]*(?:\n|$)|\/\*[\s\S]*?\*\/)+/;
const SQL_READ = /^\(*\s*(?:select|with|values|table|show|describe|explain)\b/i;
const SQL_CHANGE =
  /\b(?:insert|update|delete|merge|call|into|create|drop|alter|truncate|copy|grant|revoke|set|do|execute|refresh|nextval|setval)\b/i;
const CYPHER_READ = /^(?:match|optional|with|unwind|return)\b/i;
// A graph projection is made by a function in RETURN (gds.graph.project).
const CYPHER_CHANGE = /\b(?:create|merge|set|delete|detach|remove|drop|foreach|load|call|gds)\b/i;
const SPARQL_CHANGE = /\b(?:insert|delete|load|clear|create|drop|copy|move|add)\b/i;

function onlyReads(text: unknown, reads: RegExp, changes: RegExp): boolean {
  if (typeof text !== "string" || changes.test(text)) return false;
  // A `;` inside a string splits here too, and its remainder is then not a read.
  const statements = text
    .split(";")
    .map((s) => s.replace(LEADING_COMMENTS, ""))
    .filter((s) => s !== "");
  return statements.length > 0 && statements.every((s) => reads.test(s));
}

function onlyQueries(query: unknown): boolean {
  if (typeof query !== "string") return false;
  try {
    return parse(query).definitions.every(
      (d) => d.kind !== "OperationDefinition" || d.operation === "query",
    );
  } catch {
    return false; // not a document: not known to be a read
  }
}

/** Whether a request is known only to read, so that sending it again changes nothing. */
export function isRead(url: string, method: string, body: unknown): boolean {
  if (method === "GET" || method === "HEAD") return true;
  if (method !== "POST" || typeof body !== "string") return false;
  const { pathname } = new URL(url, window.location.origin);
  if (READ_POSTS.has(pathname)) return true;
  // The page's gRPC reads; a command goes to /data/grpc-command/.
  if (pathname.startsWith("/data/grpc/")) return true;
  if (pathname === "/data/sparql") return !SPARQL_CHANGE.test(body);
  let fields: Record<string, unknown> | null;
  try {
    fields = JSON.parse(body) as Record<string, unknown> | null;
  } catch {
    return false;
  }
  switch (pathname) {
    case "/admin/graphql":
    case "/data/graphql":
      return onlyQueries(fields?.query);
    case "/data/sql":
    case "/data/sql/explain":
      return onlyReads(fields?.sql, SQL_READ, SQL_CHANGE);
    case "/data/cypher":
      return onlyReads(fields?.query, CYPHER_READ, CYPHER_CHANGE);
    default:
      return false;
  }
}

/**
 * The response to a same-origin request, `send` making it: the server's own, never the front
 * server's answer for one that is away. A read waits for the server and is sent again; anything
 * else, and any request past the day's hours, throws {@link ServerStartingError}. `probe` is the
 * undecorated fetch.
 */
export async function whenServed(
  request: { url: string; method: string; body: unknown; signal: AbortSignal | null },
  probe: typeof window.fetch,
  send: () => Promise<Response>,
): Promise<Response> {
  const { origin } = new URL(request.url, window.location.origin);
  for (;;) {
    const res = await send();
    const answer = await startingAnswer(res);
    if (answer === null) {
      if (closedOrigin === origin) {
        closedOrigin = null;
        if (waits.size === 0) setCurrent(null);
      }
      return res;
    }
    if (!comesBack(answer)) throw closed(origin, answer);
    const back = serverBack(origin, answer, probe);
    if (!isRead(request.url, request.method, request.body)) throw new ServerStartingError(answer);
    await unlessAborted(back, request.signal);
  }
}

/** Test seam: drop every listener, wait and timer between cases. */
export function resetServerStarting(): void {
  for (const timer of timers) window.clearTimeout(timer);
  timers = new Set();
  waits.clear();
  listeners.clear();
  current = null;
  closedOrigin = null;
}
