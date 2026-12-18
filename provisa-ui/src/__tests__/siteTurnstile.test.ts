// Copyright (c) 2026 Kenneth Stott
// Canary: 6e1d8b42-37a9-4c05-9f2e-b84c0a5d71e3
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// @vitest-environment node

// Maintainer 2026-12-15: a bot submitted strangers' addresses to the release signup form, so the
// site mailed each of them. Every form carries a Cloudflare Turnstile widget, and its handler
// verifies the token with siteverify before it saves or sends anything: a request with a missing
// or failed token gets 400, saves nothing and mails nobody.

import { describe, it, expect, beforeEach, afterEach, vi } from "vitest";
import { readFileSync } from "node:fs";
import path from "node:path";
import {
  siteDb,
  d1,
  formPost,
  siteverify,
  SITE,
  SITEVERIFY_URL,
  TURNSTILE_PASS,
  type Db,
  type SiteverifyCall,
} from "../test-utils/siteD1";

// prettier-ignore
// @ts-expect-error plain ESM outside the UI's tsconfig
import { onRequestPost as subscribe } from "../../../site/functions/api/subscribe.js";
// prettier-ignore
// @ts-expect-error plain ESM outside the UI's tsconfig
import { onRequestPost as register } from "../../../site/functions/api/register.js";
// prettier-ignore
// @ts-expect-error plain ESM outside the UI's tsconfig
import { onRequestPost as contact } from "../../../site/functions/api/contact.js";

type Handler = (c: unknown) => Promise<Response>;

const SECRET = "turnstile-secret-test";

const FORMS: { name: string; handler: Handler; body: Record<string, unknown> }[] = [
  { name: "subscribe", handler: subscribe, body: { name: "Ada", email: "ada@example.com" } },
  {
    name: "register",
    handler: register,
    body: {
      company: "Acme",
      position: "CTO",
      role: "admin",
      first_name: "Ada",
      last_name: "Lovelace",
      email: "ada@example.com",
      machine_id: "m-1",
      releases: true,
    },
  },
  {
    name: "contact",
    handler: contact,
    body: { name: "Ada", email: "ada@example.com", message: "hi" },
  },
];

let db: Db;
let env: Record<string, unknown>;
let mailed: unknown[];
let verified: SiteverifyCall[];
let siteverifyDown: boolean;

function stored(): number {
  let n = 0;
  for (const table of ["release_signups", "license_registrations", "form_sends"]) {
    n += (db.prepare(`SELECT count(*) AS n FROM ${table}`).get() as { n: number }).n;
  }
  return n;
}

beforeEach(() => {
  db = siteDb();
  mailed = [];
  verified = [];
  siteverifyDown = false;
  env = {
    DB: d1(db),
    RESEND_API_KEY: "re_test",
    SALES_INBOX: "sales@example.test",
    TURNSTILE_SECRET_KEY: SECRET,
  };
  vi.stubGlobal("fetch", async (url: string, init: RequestInit) => {
    if (url === SITEVERIFY_URL && siteverifyDown) return new Response("down", { status: 503 });
    const check = siteverify(verified, url, init);
    if (check) return check;
    mailed.push(JSON.parse(String(init.body)));
    return new Response(JSON.stringify({ id: "e1" }), { status: 200 });
  });
});

afterEach(() => {
  vi.unstubAllGlobals();
  db.close();
});

for (const form of FORMS) {
  describe(`POST /api/${form.name} checks the Turnstile token`, () => {
    const send = (body: unknown) =>
      form.handler({ request: formPost(`https://provisa.dev/api/${form.name}`, body, "198.51.100.7"), env });

    it("refuses a request without a token: 400, nothing saved, nothing mailed", async () => {
      const res = await send({ ...form.body, turnstile: undefined });
      expect(res.status).toBe(400);
      expect(stored()).toBe(0);
      expect(mailed).toEqual([]);
      expect(verified).toEqual([]);
    });

    it("refuses a token siteverify rejects: 400, nothing saved, nothing mailed", async () => {
      const res = await send({ ...form.body, turnstile: "forged" });
      expect(res.status).toBe(400);
      expect(stored()).toBe(0);
      expect(mailed).toEqual([]);
    });

    it("verifies the token with the secret key and the visitor's address before sending", async () => {
      const res = await send(form.body);
      expect(res.status).toBe(200);
      expect(verified).toEqual([{ secret: SECRET, response: TURNSTILE_PASS, remoteip: "198.51.100.7" }]);
      expect(mailed).toHaveLength(1);
    });

    it("refuses every request when the secret key is not set", async () => {
      delete env.TURNSTILE_SECRET_KEY;
      const res = await send(form.body);
      expect(res.status).toBe(500);
      expect(stored()).toBe(0);
      expect(mailed).toEqual([]);
      expect(verified).toEqual([]);
    });

    it("refuses when siteverify cannot answer, and sends nothing", async () => {
      siteverifyDown = true;
      const res = await send(form.body);
      expect(res.status).toBe(502);
      expect(stored()).toBe(0);
      expect(mailed).toEqual([]);
    });
  });
}

const PAGES = {
  "index.html": "releases",
  "register.html": "register",
  "contact.html": "contact",
};

function page(name: string): string {
  return readFileSync(path.join(SITE, name), "utf8");
}

// The site key of the Turnstile widget inside the page's form, or null when the form has none.
function widgetKey(name: string, form: string): string | null {
  const body = page(name).match(new RegExp(`<form id="${form}"[\\s\\S]*?</form>`));
  expect(body, `no #${form} form in ${name}`).not.toBeNull();
  return body![0].match(/<div class="cf-turnstile" data-sitekey="([^"]+)"/)?.[1] ?? null;
}

describe("the site's forms carry the Turnstile widget", () => {
  for (const [name, form] of Object.entries(PAGES)) {
    it(`${name} loads Turnstile and renders the widget inside #${form}`, () => {
      expect(page(name)).toContain(
        '<script src="https://challenges.cloudflare.com/turnstile/v0/api.js" async defer></script>',
      );
      expect(widgetKey(name, form)).not.toBeNull();
    });

    it(`${name} posts the widget's token as turnstile`, () => {
      expect(page(name)).toMatch(/turnstile: token/);
    });
  }

  it("every page uses the one production site key", () => {
    const keys = new Set(Object.entries(PAGES).map(([name, form]) => widgetKey(name, form)));
    expect(keys.size).toBe(1);
    // A production Turnstile site key starts 0x4. Cloudflare's test keys (1x00..., 2x00..., 3x00...)
    // pass or fail every visitor, so they must never ship.
    expect([...keys][0]).toMatch(/^0x4[A-Za-z0-9_-]{10,}$/);
  });
});
