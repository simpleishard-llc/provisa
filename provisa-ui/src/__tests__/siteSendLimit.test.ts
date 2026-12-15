// Copyright (c) 2026 Kenneth Stott
// Canary: 9c51a3e7-0d84-4b2f-a6e9-37f1b8d02c45
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// @vitest-environment node

// Maintainer 2026-12-15: a bot submitted strangers' addresses to the release signup form, so the
// site mailed each of them. The forms' mail is limited per visitor address and per email address,
// and a request over a limit saves nothing and sends nothing.

import { describe, it, expect, beforeEach, afterEach, vi } from "vitest";
import { siteDb, d1, formPost, siteverify, type Db, type SiteverifyCall } from "../test-utils/siteD1";

// prettier-ignore
// @ts-expect-error plain ESM outside the UI's tsconfig
import { onRequestPost as subscribe } from "../../../site/functions/api/subscribe.js";
// prettier-ignore
// @ts-expect-error plain ESM outside the UI's tsconfig
import { onRequestPost as register } from "../../../site/functions/api/register.js";
// prettier-ignore
// @ts-expect-error plain ESM outside the UI's tsconfig
import { onRequestPost as contact } from "../../../site/functions/api/contact.js";
// prettier-ignore
// @ts-expect-error plain ESM outside the UI's tsconfig
import { PER_IP_PER_HOUR, PER_ADDRESS_PER_DAY } from "../../../site/functions/_lib/send_limit.js";

let db: Db;
let env: Record<string, unknown>;
let mailed: string[];
let verified: SiteverifyCall[];

type Handler = (c: unknown) => Promise<Response>;

function send(handler: Handler, body: unknown, ip?: string) {
  return handler({ request: formPost("https://provisa.dev/api/x", body, ip), env });
}

const signup = (email: string, name = "Ada") => ({ name, email });

function count(sql: string): number {
  return (db.prepare(sql).get() as { n: number }).n;
}

beforeEach(() => {
  db = siteDb();
  mailed = [];
  verified = [];
  env = {
    DB: d1(db),
    RESEND_API_KEY: "re_test",
    SALES_INBOX: "sales@example.test",
    TURNSTILE_SECRET_KEY: "turnstile-secret-test",
  };
  vi.stubGlobal("fetch", async (url: string, init: RequestInit) => {
    const check = siteverify(verified, url, init);
    if (check) return check;
    mailed.push(JSON.parse(String(init.body)).to[0]);
    return new Response(JSON.stringify({ id: "e1" }), { status: 200 });
  });
});

afterEach(() => {
  vi.unstubAllGlobals();
  db.close();
});

describe("form mail limits", () => {
  it("lets one visitor address send only so many form mails an hour", async () => {
    for (let i = 0; i < PER_IP_PER_HOUR; i++) {
      expect((await send(subscribe, signup(`p${i}@example.com`))).status).toBe(200);
    }
    const over = await send(subscribe, signup("stranger@example.com"));
    expect(over.status).toBe(429);
    expect(mailed).not.toContain("stranger@example.com");
    expect(count("SELECT count(*) AS n FROM release_signups WHERE email = 'stranger@example.com'")).toBe(0);
  });

  it("counts every form against the same visitor address", async () => {
    for (let i = 0; i < PER_IP_PER_HOUR; i++) {
      await send(subscribe, signup(`p${i}@example.com`));
    }
    const res = await send(contact, { name: "Ada", email: "ada@example.com", message: "hi" });
    expect(res.status).toBe(429);
    expect(mailed).not.toContain("sales@example.test");
  });

  it("does not hold back a different visitor", async () => {
    for (let i = 0; i < PER_IP_PER_HOUR; i++) {
      await send(subscribe, signup(`p${i}@example.com`));
    }
    expect((await send(subscribe, signup("other@example.com"), "203.0.113.9")).status).toBe(200);
  });

  it("mails one email address only so many confirmations a day, from any visitor", async () => {
    for (let i = 0; i < PER_ADDRESS_PER_DAY; i++) {
      expect((await send(subscribe, signup("ada@example.com"), `203.0.113.${i}`)).status).toBe(200);
    }
    const before = mailed.length;
    const res = await send(register, {
      company: "Acme",
      position: "CTO",
      role: "admin",
      first_name: "Ada",
      last_name: "Lovelace",
      email: "ada@example.com",
      machine_id: "m-1",
    }, "203.0.113.200");
    expect(res.status).toBe(429);
    expect(mailed.length).toBe(before);
    expect(count("SELECT count(*) AS n FROM license_registrations")).toBe(0);
  });

  it("mails an email address at most one confirmation in 24 hours", async () => {
    expect((await send(subscribe, signup("ada@example.com"), "203.0.113.1")).status).toBe(200);
    const again = await send(subscribe, signup("ada@example.com", "Bob"), "203.0.113.2");
    expect(again.status).toBe(429);
    expect(mailed).toEqual(["ada@example.com"]);
    expect(count("SELECT count(*) AS n FROM release_signups WHERE name = 'Bob'")).toBe(0);

    db.prepare("UPDATE form_sends SET at = datetime('now', '-25 hours')").run();
    expect((await send(subscribe, signup("ada@example.com"), "203.0.113.3")).status).toBe(200);
  });

  it("refuses a request that did not come through Cloudflare and sends nothing", async () => {
    const request = new Request("https://provisa.dev/api/subscribe", {
      method: "POST",
      body: JSON.stringify(signup("ada@example.com")),
    });
    const res = await subscribe({ request, env });
    expect(res.status).toBe(400);
    expect(mailed).toEqual([]);
  });
});
