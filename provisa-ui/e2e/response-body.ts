// Copyright (c) 2026 Kenneth Stott
// Canary: 475f9314-9f22-4159-8315-9d9af520ead0
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import type { Page, Request, Response, Route } from "@playwright/test";

/**
 * A response with its body, read the moment the response arrives. Chromium evicts a response body
 * from its inspector cache under load, so a body read after the fact can fail with "Request
 * content was evicted from inspector cache" (run 45698524787). Wrap a `page.waitForResponse`
 * promise in this so the read happens in the same step as the arrival, not later in the test.
 */
export interface ResponseWithBody {
  response: Response;
  text: string;
  json<T>(): T;
}

export function withBody(arrival: Promise<Response>): Promise<ResponseWithBody> {
  return arrival.then(async (response) => {
    const text = await response.text();
    return { response, text, json: <T>() => JSON.parse(text) as T };
  });
}

/** What the server answered each statement of a graph frame's query with, where that is a refusal: the
 * frame's own answer is a 200 whatever its statements come to ("results": "each"). */
export function refusedStatements(text: string): unknown[] {
  const { results } = JSON.parse(text) as { results: { status: number }[] };
  if (results.length === 0) throw new Error("the frame's query was answered with no statement");
  return results.filter((r) => r.status !== 200);
}

/** An answer read in the test process: the request it answers, its status and its body. */
export interface Answer {
  request: Request;
  ok: boolean;
  status: number;
  text: string;
}

/** The answers to a page's POSTs to one endpoint, in the order they come. */
export interface Answers {
  /** The next answer not yet taken: ask before the action that sends its request. */
  next(): Promise<Answer>;
  /** Stop reading the endpoint's answers. */
  stop(): Promise<void>;
}

/**
 * Read every answer to the page's POSTs to a URL ending in `suffix` in the test process, through
 * `route.fetch`, and hand the page the same answer. A body read through `Response.text()` comes
 * from Chromium's inspector cache, which evicted a /data/sql answer even when read the moment it
 * arrived (`withBody`, run 48560222032: "Request content was evicted from inspector cache"); a
 * routed answer is read before the page has it, from no cache.
 *
 * Routed on the page's context, not the page: page routes run before context routes, so a test
 * that sends the page's API calls to another backend with its own page route and
 * `route.fallback({ url })` (source-to-query-olap-lake-trino.spec.ts routes them to the
 * Trino-backed server) has its URL applied before this handler fetches. Routed on the page, the
 * last route registered runs first: this handler fetched the original URL, the default backend
 * answered, and the Trino lane's statements met V006 (run 48639180392).
 */
export async function answersTo(page: Page, suffix: string): Promise<Answers> {
  const arrived: Answer[] = [];
  const waiting: ((answer: Answer) => void)[] = [];
  const matches = (url: URL) => url.pathname.endsWith(suffix);
  const handler = async (route: Route) => {
    const request = route.request();
    if (request.method() !== "POST" || request.frame().page() !== page) {
      await route.fallback();
      return;
    }
    // No timeout of its own: the test's own deadline bounds the wait, as it bounds the page's.
    const response = await route.fetch({ timeout: 0 });
    const text = await response.text();
    const answer = { request, ok: response.ok(), status: response.status(), text };
    const waiter = waiting.shift();
    if (waiter) waiter(answer);
    else arrived.push(answer);
    await route.fulfill({ response, body: text });
  };
  const context = page.context();
  await context.route(matches, handler);
  return {
    next() {
      const ready = arrived.shift();
      if (ready) return Promise.resolve(ready);
      return new Promise<Answer>((resolve) => waiting.push(resolve));
    },
    stop: () => context.unroute(matches, handler),
  };
}
