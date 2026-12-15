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

// Cloudflare sets CF-Connecting-IP on every request it forwards to a Pages Function.
export function formPost(url: string, body: unknown, ip = "198.51.100.7"): Request {
  return new Request(url, {
    method: "POST",
    headers: { "CF-Connecting-IP": ip },
    body: typeof body === "string" ? body : JSON.stringify(body),
  });
}
