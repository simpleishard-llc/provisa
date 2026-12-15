// Copyright (c) 2026 Kenneth Stott
// Canary: 0f6b2d8e-41c7-4a95-9e3b-8d21c5f7a604
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// @vitest-environment node

// REQ-2286 (split from REQ-1052): the marketing site's Contact sales form mails the enquiry to the
// sales inbox. The Pages Function under site/functions runs here against a stub Resend API, so no
// real email is ever sent.

import { describe, it, expect, beforeEach, afterEach, vi } from "vitest";
import { readFileSync } from "node:fs";
import path from "node:path";

// prettier-ignore
// @ts-expect-error plain ESM outside the UI's tsconfig
import { onRequestPost as contact } from "../../../site/functions/api/contact.js";

import { siteDb, d1, formPost, siteverify, type Db, type SiteverifyCall } from "../test-utils/siteD1";

const SITE = path.resolve(__dirname, "../../../site");
const INBOX = "sales-inbox@example.test";

interface Sent {
  from: string;
  to: string[];
  reply_to?: string;
  subject: string;
  text: string;
  html?: string;
}

let sent: Sent[];
let failEmail: boolean;
let env: Record<string, unknown>;
let db: Db;
const verified: SiteverifyCall[] = [];

const ENQUIRY = {
  name: "Ada Lovelace",
  email: "Ada@Example.com",
  company: "Analytical Engines",
  message: "We want Provisa for 400 analysts.\nCan we talk pricing?",
};

function post(body: unknown) {
  return contact({ request: formPost("https://provisa.dev/api/contact", body), env }) as Promise<Response>;
}

beforeEach(() => {
  sent = [];
  failEmail = false;
  db = siteDb();
  env = { DB: d1(db), RESEND_API_KEY: "re_test", SALES_INBOX: INBOX, TURNSTILE_SECRET_KEY: "turnstile-secret-test" };
  vi.stubGlobal("fetch", async (url: string, init: RequestInit) => {
    const check = siteverify(verified, url, init);
    if (check) return check;
    expect(new URL(url).pathname).toBe("/emails");
    if (failEmail) return new Response(JSON.stringify({ message: "down" }), { status: 500 });
    sent.push(JSON.parse(String(init.body)));
    return new Response(JSON.stringify({ id: "e1" }), { status: 200 });
  });
});

afterEach(() => {
  vi.unstubAllGlobals();
  db.close();
});

describe("REQ-2286 POST /api/contact", () => {
  it("sends one email carrying the name, email, company and message to the sales inbox", async () => {
    const res = await post(ENQUIRY);
    expect(res.status).toBe(200);
    expect(await res.json()).toEqual({ ok: true });

    expect(sent).toHaveLength(1);
    const mail = sent[0];
    expect(mail.to).toEqual([INBOX]);
    expect(mail.from).toMatch(/@provisa\.dev>$/);
    // Sales answers the visitor by replying.
    expect(mail.reply_to).toBe("ada@example.com");
    expect(mail.subject).toContain("Ada Lovelace");
    for (const value of ["Ada Lovelace", "ada@example.com", "Analytical Engines", ENQUIRY.message]) {
      expect(mail.text).toContain(value);
    }
  });

  it("company is optional", async () => {
    const res = await post({ ...ENQUIRY, company: "" });
    expect(res.status).toBe(200);
    expect(sent).toHaveLength(1);
    expect(sent[0].text).not.toContain("Company:");
  });

  it("escapes the visitor's text in the html part", async () => {
    await post({ ...ENQUIRY, name: "<b>Ada</b>", message: "<script>x</script>" });
    expect(sent[0].html).toContain("&lt;b&gt;Ada&lt;/b&gt;");
    expect(sent[0].html).not.toContain("<script>");
  });

  it("keeps a single-line name and company on one line in the subject", async () => {
    await post({ ...ENQUIRY, name: "Ada\r\nBcc: x@y.z", company: "A\nB" });
    expect(sent[0].subject).not.toMatch(/[\r\n]/);
    expect(sent[0].subject).toContain("Ada Bcc: x@y.z");
  });

  for (const [field, value, error] of [
    ["name", "  ", "Please enter your name."],
    ["name", "x".repeat(201), "Please enter your name."],
    ["email", "not-an-email", "Please enter a valid email."],
    ["message", " ", "Please enter a message."],
    ["message", "x".repeat(5001), "Please keep the message under 5000 characters."],
    ["company", "x".repeat(201), "Please keep the company under 200 characters."],
  ] as const) {
    it(`refuses ${field}=${value.length > 20 ? `${value.length} chars` : JSON.stringify(value)} by name`, async () => {
      const res = await post({ ...ENQUIRY, [field]: value });
      expect(res.status).toBe(400);
      expect(await res.json()).toEqual({ error: error });
      expect(sent).toHaveLength(0);
    });
  }

  it("refuses a body that is not JSON", async () => {
    expect((await post("{")).status).toBe(400);
    expect(sent).toHaveLength(0);
  });

  it("drops a honeypot submission without mailing", async () => {
    const res = await post({ ...ENQUIRY, website: "spam.example" });
    expect(res.status).toBe(200);
    expect(sent).toHaveLength(0);
  });

  it("refuses to accept the enquiry when no sales inbox is configured", async () => {
    delete env.SALES_INBOX;
    const res = await post(ENQUIRY);
    expect(res.status).toBe(500);
    expect((await res.json()).error).toMatch(/not configured/);
    expect(sent).toHaveLength(0);
  });

  it("reports a failed send as an error, not a confirmation", async () => {
    failEmail = true;
    const res = await post(ENQUIRY);
    expect(res.status).toBe(502);
    expect((await res.json()).ok).toBeUndefined();
  });
});

describe("REQ-2286 contact page", () => {
  const html = readFileSync(path.join(SITE, "contact.html"), "utf8");

  it("takes a name, an email, an optional company and a message", () => {
    for (const name of ["name", "email", "company"]) {
      expect(html).toMatch(new RegExp(`<input [^>]*name="${name}"`));
    }
    expect(html).toMatch(/<textarea [^>]*name="message"/);
    for (const name of ["name", "email"]) {
      expect(html).toMatch(new RegExp(`<input [^>]*name="${name}"[^>]*required`));
    }
    expect(html).toMatch(/<textarea [^>]*name="message"[^>]*required/);
    expect(html).not.toMatch(/name="company"[^>]*required/);
  });

  it("posts to /api/contact", () => {
    expect(html).toMatch(/fetch\('\/api\/contact'/);
  });

  it("the home page links to it", () => {
    const home = readFileSync(path.join(SITE, "index.html"), "utf8");
    expect(home).toMatch(/<a [^>]*href="\/contact"[^>]*>Contact sales<\/a>/);
  });
});
