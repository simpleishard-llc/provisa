// Copyright (c) 2026 Kenneth Stott
// Canary: 2b7f4e91-6c3d-4a85-9e10-d58a3c7b4f26
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// The site's D1 database for the site/functions tests: the real site/schema.sql in an in-memory
// SQLite (D1 is SQLite), behind the slice of the D1 API the functions use.

import { createRequire } from "node:module";
import { readFileSync } from "node:fs";
import path from "node:path";

export const SITE = path.resolve(__dirname, "../../../site");

// node:sqlite is experimental; createRequire keeps vite from resolving it as a package.
const { DatabaseSync } = createRequire(import.meta.url)("node:sqlite");

export type Db = InstanceType<typeof DatabaseSync>;

export function siteDb(): Db {
  const db: Db = new DatabaseSync(":memory:");
  db.exec(readFileSync(path.join(SITE, "schema.sql"), "utf8"));
  return db;
}

// prepare(sql).bind(...).run() / .first().
export function d1(db: Db) {
  return {
    prepare(sql: string) {
      let args: unknown[] = [];
      const stmt = {
        bind(...a: unknown[]) {
          args = a;
          return stmt;
        },
        async run() {
          db.prepare(sql).run(...args);
          return { success: true };
        },
        async first() {
          return db.prepare(sql).get(...args) ?? null;
        },
      };
      return stmt;
    },
  };
}

// The Turnstile token the siteverify stub accepts; any other token fails the check.
export const TURNSTILE_PASS = "turnstile-pass";
export const SITEVERIFY_URL = "https://challenges.cloudflare.com/turnstile/v0/siteverify";

// Cloudflare sets CF-Connecting-IP on every request it forwards to a Pages Function. A form body
// carries the visitor's Turnstile token as `turnstile`; one that names no `turnstile` key gets the
// passing token, as the page's solved widget would give it.
export function formPost(url: string, body: unknown, ip = "198.51.100.7"): Request {
  const payload =
    body !== null && typeof body === "object" && !("turnstile" in body)
      ? { ...body, turnstile: TURNSTILE_PASS }
      : body;
  return new Request(url, {
    method: "POST",
    headers: { "CF-Connecting-IP": ip },
    body: typeof payload === "string" ? payload : JSON.stringify(payload),
  });
}

export interface SiteverifyCall {
  secret: string | null;
  response: string | null;
  remoteip: string | null;
}

// Turnstile's siteverify endpoint: answers success for TURNSTILE_PASS. Returns null for any other
// URL so a test's fetch stub can hand the request on to its mail stub.
export function siteverify(calls: SiteverifyCall[], url: string, init: RequestInit): Response | null {
  if (url !== SITEVERIFY_URL) return null;
  const form = init.body as FormData;
  const call = {
    secret: form.get("secret") as string | null,
    response: form.get("response") as string | null,
    remoteip: form.get("remoteip") as string | null,
  };
  calls.push(call);
  const success = call.response === TURNSTILE_PASS;
  return new Response(
    JSON.stringify(success ? { success } : { success, "error-codes": ["invalid-input-response"] }),
    { status: 200 },
  );
}
