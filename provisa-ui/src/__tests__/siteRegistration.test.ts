// Copyright (c) 2026 Kenneth Stott
// Canary: 7e2c91d4-5a38-4f06-b1d9-3c8a6f20e754
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// @vitest-environment node

// REQ-1793 (double opt-in license registration) and REQ-2362 (double opt-in release emails): the
// Cloudflare Pages Functions under site/functions run here against the real site/schema.sql in an
// in-memory SQLite (D1 is SQLite) and a stub Resend API that keeps contacts and segments.

import { describe, it, expect, beforeEach, afterEach, vi } from "vitest";
import { createRequire } from "node:module";
import { readFileSync } from "node:fs";
import { generateKeyPairSync, verify } from "node:crypto";
import path from "node:path";
import { formPost, siteverify, type SiteverifyCall } from "../test-utils/siteD1";

import { onRequestPost as register } from "../../../site/functions/api/register.js";
import {
  onRequestGet as registerConfirmPage,
  onRequestPost as registerConfirm,
} from "../../../site/functions/api/register/confirm.js";
import { onRequestPost as subscribe } from "../../../site/functions/api/subscribe.js";
import {
  onRequestGet as subscribeConfirmPage,
  onRequestPost as subscribeConfirm,
} from "../../../site/functions/api/subscribe/confirm.js";
import { canonicalPayload } from "../../../site/functions/_lib/license.js";

const SITE = path.resolve(__dirname, "../../../site");
const SEGMENT = "seg-releases";

// node:sqlite is experimental; createRequire keeps vite from resolving it as a package.
const { DatabaseSync } = createRequire(import.meta.url)("node:sqlite");

type Db = InstanceType<typeof DatabaseSync>;

// The slice of the D1 API the functions use: prepare(sql).bind(...).run() / .first().
function d1(db: Db) {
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

interface Sent {
  to: string;
  subject: string;
  text: string;
  attachments?: { filename: string; content: string }[];
}

class ResendStub {
  sent: Sent[] = [];
  contacts = new Map<string, { first_name?: string; unsubscribed: boolean }>();
  segments = new Map<string, Set<string>>();
  calls: string[] = [];
  failEmail = false;
  failSegment = false;

  handler = async (url: string, init: RequestInit): Promise<Response> => {
    const u = new URL(url);
    const method = init.method ?? "GET";
    this.calls.push(`${method} ${u.pathname}`);
    const body = init.body ? JSON.parse(String(init.body)) : undefined;
    const ok = (o: unknown = {}, status = 200) => new Response(JSON.stringify(o), { status });
    if (u.pathname === "/emails") {
      if (this.failEmail) return ok({ message: "down" }, 500);
      this.sent.push({
        to: body.to[0],
        subject: body.subject,
        text: body.text,
        attachments: body.attachments,
      });
      return ok({ id: "e1" });
    }
    const contact = u.pathname.match(/^\/contacts\/([^/]+)$/);
    const inSegment = u.pathname.match(/^\/contacts\/([^/]+)\/segments\/([^/]+)$/);
    if (u.pathname === "/contacts" && method === "POST") {
      this.contacts.set(body.email, { first_name: body.first_name, unsubscribed: body.unsubscribed });
      return ok({ id: "c1" });
    }
    if (contact && method === "GET") {
      const email = decodeURIComponent(contact[1]);
      return this.contacts.has(email) ? ok({ email }) : ok({ message: "not found" }, 404);
    }
    if (contact && method === "PATCH") {
      const email = decodeURIComponent(contact[1]);
      this.contacts.get(email)!.unsubscribed = body.unsubscribed;
      return ok();
    }
    if (inSegment && method === "POST") {
      if (this.failSegment) return ok({ message: "down" }, 500);
      const email = decodeURIComponent(inSegment[1]);
      if (!this.segments.has(inSegment[2])) this.segments.set(inSegment[2], new Set());
      this.segments.get(inSegment[2])!.add(email);
      return ok();
    }
    return ok({ message: `unhandled ${method} ${u.pathname}` }, 500);
  };

  inSegment(email: string) {
    return this.segments.get(SEGMENT)?.has(email) ?? false;
  }
}

const { publicKey, privateKey } = generateKeyPairSync("ed25519");
const PRIVATE_B64 = privateKey.export({ format: "der", type: "pkcs8" }).toString("base64");

let db: Db;
let resend: ResendStub;
let env: Record<string, unknown>;

const REG = {
  company: "Acme",
  position: "CTO",
  role: "admin",
  first_name: "Ada",
  last_name: "Lovelace",
  email: "Ada@Example.com",
  machine_id: "m-123",
};

function post(handler: typeof register, body: unknown) {
  return handler({ request: formPost("https://provisa.dev/api/x", body), env });
}

// Opening the emailed link: what a person, a mail security scanner or a link previewer does.
function open(handler: typeof register, route: string, token: string) {
  const request = new Request(`https://provisa.dev/api/${route}/confirm?token=${token}`);
  return handler({ request, env });
}

// Pressing Confirm on the page the link opens: the form POSTs the token.
function click(handler: typeof register, route: string, token: string) {
  const request = new Request(`https://provisa.dev/api/${route}/confirm`, {
    method: "POST",
    headers: { "content-type": "application/x-www-form-urlencoded" },
    body: new URLSearchParams({ token }).toString(),
  });
  return handler({ request, env });
}

// The page's single form: POST to the confirm route with the token, and one Confirm button.
function expectConfirmForm(body: string, route: string, token: string) {
  const forms = body.match(/<form\b[^>]*>/g) ?? [];
  expect(forms).toHaveLength(1);
  expect(forms[0]).toMatch(/method="post"/i);
  expect(forms[0]).toContain(`action="/api/${route}/confirm"`);
  expect(body).toContain(`<input type="hidden" name="token" value="${token}">`);
  expect(body.match(/<button\b[^>]*>Confirm<\/button>/g)).toHaveLength(1);
}

function row(table: string, where = "1=1") {
  return db.prepare(`SELECT * FROM ${table} WHERE ${where}`).get() as Record<string, unknown>;
}

function ageRow(table: string, hours: number) {
  db.prepare(`UPDATE ${table} SET created_at = datetime('now', ?)`).run(`-${hours} hours`);
}

// An address gets at most one confirmation mail in 24 hours (functions/_lib/send_limit.js), so a
// second signup for the same address is the next day's.
function nextDay() {
  db.prepare("UPDATE form_sends SET at = datetime('now', '-25 hours')").run();
}

function linkToken(mail: Sent): string {
  const m = mail.text.match(/token=([0-9a-f]{64})/);
  expect(m, `no confirmation link in: ${mail.text}`).not.toBeNull();
  return m![1];
}

beforeEach(() => {
  db = new DatabaseSync(":memory:");
  db.exec(readFileSync(path.join(SITE, "schema.sql"), "utf8"));
  resend = new ResendStub();
  env = {
    DB: d1(db),
    RESEND_API_KEY: "re_test",
    RESEND_RELEASES_SEGMENT_ID: SEGMENT,
    LICENSE_PRIVATE_KEY_PKCS8_B64: PRIVATE_B64,
    TURNSTILE_SECRET_KEY: "turnstile-secret-test",
  };
  const verified: SiteverifyCall[] = [];
  vi.stubGlobal("fetch", (url: string, init: RequestInit) => siteverify(verified, url, init) ?? resend.handler(url, init));
});

afterEach(() => {
  vi.unstubAllGlobals();
  db.close();
});

describe("REQ-1793 register form", () => {
  const html = readFileSync(path.join(SITE, "register.html"), "utf8");

  it("collects company, position, role, first/last name, email, optional phone and machine_id", () => {
    for (const name of ["company", "position", "role", "first_name", "last_name", "email", "phone", "machine_id"]) {
      expect(html).toMatch(new RegExp(`<input [^>]*name="${name}"`));
    }
    expect(html).toMatch(/name="phone"[^>]*placeholder="Phone \(optional\)"/);
    expect(html).not.toMatch(/name="phone"[^>]*required/);
    for (const name of ["company", "position", "role", "first_name", "last_name", "email", "machine_id"]) {
      expect(html).toMatch(new RegExp(`name="${name}"[^>]*required`));
    }
  });

  it("posts the form to /api/register", () => {
    expect(html).toMatch(/fetch\('\/api\/register'/);
  });
});

describe("REQ-1793 POST /api/register", () => {
  it("stores an unconfirmed registration and emails a confirmation link, not a license", async () => {
    const res = await post(register, REG);
    expect(res.status).toBe(200);
    expect(await res.json()).toEqual({ ok: true });

    const stored = row("license_registrations");
    expect(stored.email).toBe("ada@example.com");
    expect(stored.confirmed_at).toBeNull();
    expect(stored.phone).toBeNull();

    expect(resend.sent).toHaveLength(1);
    const mail = resend.sent[0];
    expect(mail.to).toBe("ada@example.com");
    expect(mail.attachments).toBeUndefined();
    expect(linkToken(mail)).toBe(stored.token);
    expect(mail.text).toContain("https://provisa.dev/api/register/confirm?token=");
  });

  it("keeps an optional phone", async () => {
    await post(register, { ...REG, phone: " 555-0100 " });
    expect(row("license_registrations").phone).toBe("555-0100");
  });

  for (const field of ["company", "position", "role", "first_name", "last_name", "machine_id"]) {
    it(`rejects a missing ${field}`, async () => {
      const res = await post(register, { ...REG, [field]: "  " });
      expect(res.status).toBe(400);
      expect(db.prepare("SELECT count(*) c FROM license_registrations").get()).toEqual({ c: 0 });
      expect(resend.sent).toHaveLength(0);
    });
  }

  it("rejects an invalid email and a body that is not JSON", async () => {
    expect((await post(register, { ...REG, email: "not-an-email" })).status).toBe(400);
    expect((await post(register, "{")).status).toBe(400);
    expect(resend.sent).toHaveLength(0);
  });

  it("re-registering the same machine replaces the pending row and invalidates the old link", async () => {
    await post(register, REG);
    const first = linkToken(resend.sent[0]);
    nextDay();
    expect((await post(register, REG)).status).toBe(200);
    expect(db.prepare("SELECT count(*) c FROM license_registrations").get()).toEqual({ c: 1 });
    expect(row("license_registrations").token).not.toBe(first);
    expect((await click(registerConfirm, "register", first)).status).toBe(404);
  });

  it("reports a failed confirmation email as an error", async () => {
    resend.failEmail = true;
    expect((await post(register, REG)).status).toBe(502);
  });
});

describe("REQ-1793 GET and POST /api/register/confirm", () => {
  async function registered() {
    await post(register, { ...REG, phone: "555-0100" });
    resend.sent.length = 0;
    resend.calls.length = 0;
    return row("license_registrations").token as string;
  }

  it("opening the link changes nothing: no license is signed or sent, and the page asks for a click", async () => {
    const token = await registered();
    const res = await open(registerConfirmPage, "register", token);
    expect(res.status).toBe(200);
    expectConfirmForm(await res.text(), "register", token);
    expect(row("license_registrations").confirmed_at).toBeNull();
    expect(resend.calls).toEqual([]);
    expect(resend.sent).toHaveLength(0);
  });

  it("opening the link with the release box ticked adds no contact", async () => {
    await post(register, { ...REG, releases: true });
    resend.calls.length = 0;
    const token = row("license_registrations").token as string;
    await open(registerConfirmPage, "register", token);
    await open(registerConfirmPage, "register", token);
    expect(resend.calls).toEqual([]);
    expect(row("release_signups").confirmed_at).toBeNull();
    expect(row("license_registrations").confirmed_at).toBeNull();
  });

  it("opening a malformed, unknown or expired link shows the error without a Confirm button", async () => {
    const token = await registered();
    expect((await open(registerConfirmPage, "register", "abc")).status).toBe(400);
    expect((await open(registerConfirmPage, "register", "0".repeat(64))).status).toBe(404);
    ageRow("license_registrations", 49);
    const res = await open(registerConfirmPage, "register", token);
    expect(res.status).toBe(410);
    expect(await res.text()).not.toContain("<form");
    expect(resend.calls).toEqual([]);
  });

  it("opening an already confirmed link says so without a Confirm button", async () => {
    const token = await registered();
    await click(registerConfirm, "register", token);
    resend.calls.length = 0;
    const res = await open(registerConfirmPage, "register", token);
    const body = await res.text();
    expect(body).toContain("Already confirmed");
    expect(body).not.toContain("<form");
    expect(resend.calls).toEqual([]);
  });

  it("signs the license and emails it as license.json only on click", async () => {
    const token = await registered();
    expect(resend.sent).toHaveLength(0);

    const res = await click(registerConfirm, "register", token);
    expect(res.status).toBe(200);
    expect(await res.text()).toContain("Registration confirmed");
    expect(row("license_registrations").confirmed_at).not.toBeNull();

    expect(resend.sent).toHaveLength(1);
    const mail = resend.sent[0];
    expect(mail.to).toBe("ada@example.com");
    expect(mail.attachments).toHaveLength(1);
    expect(mail.attachments![0].filename).toBe("license.json");
    const license = JSON.parse(Buffer.from(mail.attachments![0].content, "base64").toString("utf8"));
    expect(license).toMatchObject({
      company: "Acme",
      position: "CTO",
      role: "admin",
      first_name: "Ada",
      last_name: "Lovelace",
      email: "ada@example.com",
      machine_id: "m-123",
      phone: "555-0100",
    });
    expect(license.issued_at).toMatch(/^\d{4}-\d{2}-\d{2}$/);

    // The signature is over the canonical payload the Python verifier re-derives.
    const sig = Buffer.from(license.sig, "hex");
    expect(verify(null, canonicalPayload(license), publicKey, sig)).toBe(true);
    const tampered = { ...license, machine_id: "m-999" };
    expect(verify(null, canonicalPayload(tampered), publicKey, sig)).toBe(false);
  });

  it("canonical payload matches Python json.dumps(sort_keys, compact, ensure_ascii)", () => {
    // Generated with: json.dumps({...}, sort_keys=True, separators=(",", ":"))
    const python = '{"a":"\\u00e9","email":"x@y.z","n":"\\ud83d\\ude00\\"\\\\\\n\\u007f","sig_not":"q"}';
    const text = new TextDecoder().decode(
      canonicalPayload({ sig_not: "q", n: '\u{1F600}"\\\n\u007f', email: "x@y.z", a: "é", sig: "dropped" }),
    );
    expect(text).toBe(python);
  });

  it("omits phone from the license when none was given", async () => {
    await post(register, REG);
    resend.sent.length = 0;
    await click(registerConfirm, "register", row("license_registrations").token as string);
    const license = JSON.parse(Buffer.from(resend.sent[0].attachments![0].content, "base64").toString("utf8"));
    expect(license).not.toHaveProperty("phone");
  });

  it("a second click does not send the license again", async () => {
    const token = await registered();
    await click(registerConfirm, "register", token);
    resend.sent.length = 0;
    const res = await click(registerConfirm, "register", token);
    expect(res.status).toBe(200);
    expect(await res.text()).toContain("Already confirmed");
    expect(resend.sent).toHaveLength(0);
  });

  it("refuses a link older than 48 hours and sends nothing", async () => {
    const token = await registered();
    ageRow("license_registrations", 49);
    const res = await click(registerConfirm, "register", token);
    expect(res.status).toBe(410);
    expect(resend.sent).toHaveLength(0);
    expect(row("license_registrations").confirmed_at).toBeNull();
  });

  it("accepts a link just inside 48 hours", async () => {
    const token = await registered();
    ageRow("license_registrations", 47);
    expect((await click(registerConfirm, "register", token)).status).toBe(200);
  });

  it("refuses a malformed and an unknown token", async () => {
    await registered();
    expect((await click(registerConfirm, "register", "abc")).status).toBe(400);
    expect((await click(registerConfirm, "register", "0".repeat(64))).status).toBe(404);
    expect(resend.sent).toHaveLength(0);
  });

  it("a failed license email leaves the registration unconfirmed so the link can be retried", async () => {
    const token = await registered();
    resend.failEmail = true;
    expect((await click(registerConfirm, "register", token)).status).toBe(502);
    expect(row("license_registrations").confirmed_at).toBeNull();
    resend.failEmail = false;
    expect((await click(registerConfirm, "register", token)).status).toBe(200);
    expect(resend.sent).toHaveLength(1);
  });

  it("a signing failure sends no license", async () => {
    const token = await registered();
    env.LICENSE_PRIVATE_KEY_PKCS8_B64 = "AAAA";
    expect((await click(registerConfirm, "register", token)).status).toBe(500);
    expect(resend.sent).toHaveLength(0);
    expect(row("license_registrations").confirmed_at).toBeNull();
  });
});

describe("REQ-2362 home page release form", () => {
  const home = readFileSync(path.join(SITE, "index.html"), "utf8");
  const regPage = readFileSync(path.join(SITE, "register.html"), "utf8");

  it("takes a first name and an email and posts to /api/subscribe", () => {
    expect(home).toMatch(/<form id="releases"/);
    expect(home).toMatch(/<input [^>]*name="name"[^>]*placeholder="First name"/);
    expect(home).toMatch(/<input [^>]*name="email"/);
    expect(home).toMatch(/fetch\('\/api\/subscribe'/);
  });

  it("the licence-form release box is optional and unticked", () => {
    const box = regPage.match(/<input type="checkbox" name="releases"[^>]*>/);
    expect(box).not.toBeNull();
    expect(box![0]).not.toMatch(/checked|required/);
  });
});

describe("REQ-2362 POST /api/subscribe", () => {
  it("stores a pending signup and emails a link; the address is not in the segment before the click", async () => {
    const res = await post(subscribe, { name: "Ada", email: "Ada@Example.com" });
    expect(res.status).toBe(200);
    expect(row("release_signups")).toMatchObject({ email: "ada@example.com", name: "Ada", confirmed_at: null });
    expect(resend.sent).toHaveLength(1);
    expect(linkToken(resend.sent[0])).toBe(row("release_signups").token);
    expect(resend.sent[0].text).toContain("https://provisa.dev/api/subscribe/confirm?token=");
    expect(resend.calls.filter((c) => c.includes("/contacts"))).toEqual([]);
    expect(resend.inSegment("ada@example.com")).toBe(false);
  });

  it("rejects a missing name, an invalid email and a body that is not JSON", async () => {
    expect((await post(subscribe, { name: " ", email: "a@b.co" })).status).toBe(400);
    expect((await post(subscribe, { name: "Ada", email: "nope" })).status).toBe(400);
    expect((await post(subscribe, "{")).status).toBe(400);
    expect(db.prepare("SELECT count(*) c FROM release_signups").get()).toEqual({ c: 0 });
    expect(resend.sent).toHaveLength(0);
  });

  it("drops a honeypot submission without storing or emailing", async () => {
    const res = await post(subscribe, { name: "Bot", email: "bot@example.com", company: "spam" });
    expect(res.status).toBe(200);
    expect(db.prepare("SELECT count(*) c FROM release_signups").get()).toEqual({ c: 0 });
    expect(resend.sent).toHaveLength(0);
  });

  it("signing up again replaces the token and the earlier link stops working", async () => {
    await post(subscribe, { name: "Ada", email: "ada@example.com" });
    const first = linkToken(resend.sent[0]);
    nextDay();
    expect((await post(subscribe, { name: "Ada", email: "ada@example.com" })).status).toBe(200);
    expect(db.prepare("SELECT count(*) c FROM release_signups").get()).toEqual({ c: 1 });
    expect((await click(subscribeConfirm, "subscribe", first)).status).toBe(404);
  });

  it("reports a failed confirmation email as an error", async () => {
    resend.failEmail = true;
    expect((await post(subscribe, { name: "Ada", email: "ada@example.com" })).status).toBe(502);
  });
});

describe("REQ-2362 GET and POST /api/subscribe/confirm", () => {
  async function signedUp() {
    await post(subscribe, { name: "Ada", email: "ada@example.com" });
    resend.sent.length = 0;
    return row("release_signups").token as string;
  }

  it("opening the link changes nothing: no contact, no segment, nothing saved, and the page asks for a click", async () => {
    const token = await signedUp();
    resend.calls.length = 0;
    const res = await open(subscribeConfirmPage, "subscribe", token);
    expect(res.status).toBe(200);
    expectConfirmForm(await res.text(), "subscribe", token);
    await open(subscribeConfirmPage, "subscribe", token);
    expect(row("release_signups").confirmed_at).toBeNull();
    expect(resend.calls).toEqual([]);
    expect(resend.contacts.size).toBe(0);
    expect(resend.inSegment("ada@example.com")).toBe(false);
    expect(resend.sent).toHaveLength(0);
  });

  it("opening a malformed, unknown or expired link shows the error without a Confirm button", async () => {
    const token = await signedUp();
    resend.calls.length = 0;
    expect((await open(subscribeConfirmPage, "subscribe", "abc")).status).toBe(400);
    expect((await open(subscribeConfirmPage, "subscribe", "0".repeat(64))).status).toBe(404);
    ageRow("release_signups", 49);
    const res = await open(subscribeConfirmPage, "subscribe", token);
    expect(res.status).toBe(410);
    expect(await res.text()).not.toContain("<form");
    expect(resend.calls).toEqual([]);
  });

  it("opening an already confirmed link says so without a Confirm button", async () => {
    const token = await signedUp();
    await click(subscribeConfirm, "subscribe", token);
    resend.calls.length = 0;
    const body = await (await open(subscribeConfirmPage, "subscribe", token)).text();
    expect(body).toContain("already confirmed");
    expect(body).not.toContain("<form");
    expect(resend.calls).toEqual([]);
  });

  it("adds the address to the release segment on click", async () => {
    const token = await signedUp();
    expect(resend.inSegment("ada@example.com")).toBe(false);
    const res = await click(subscribeConfirm, "subscribe", token);
    expect(res.status).toBe(200);
    expect(resend.inSegment("ada@example.com")).toBe(true);
    expect(resend.contacts.get("ada@example.com")).toEqual({ first_name: "Ada", unsubscribed: false });
    expect(row("release_signups").confirmed_at).not.toBeNull();
  });

  it("re-subscribes an existing contact that had unsubscribed", async () => {
    resend.contacts.set("ada@example.com", { unsubscribed: true });
    await click(subscribeConfirm, "subscribe", await signedUp());
    expect(resend.contacts.get("ada@example.com")!.unsubscribed).toBe(false);
    expect(resend.inSegment("ada@example.com")).toBe(true);
  });

  it("refuses a link older than 48 hours and adds nothing", async () => {
    const token = await signedUp();
    ageRow("release_signups", 49);
    expect((await click(subscribeConfirm, "subscribe", token)).status).toBe(410);
    expect(resend.inSegment("ada@example.com")).toBe(false);
    expect(row("release_signups").confirmed_at).toBeNull();
  });

  it("accepts a link just inside 48 hours", async () => {
    const token = await signedUp();
    ageRow("release_signups", 47);
    expect((await click(subscribeConfirm, "subscribe", token)).status).toBe(200);
    expect(resend.inSegment("ada@example.com")).toBe(true);
  });

  it("refuses a malformed and an unknown token", async () => {
    await signedUp();
    expect((await click(subscribeConfirm, "subscribe", "abc")).status).toBe(400);
    expect((await click(subscribeConfirm, "subscribe", "0".repeat(64))).status).toBe(404);
    const noBody = new Request("https://provisa.dev/api/subscribe/confirm", { method: "POST" });
    expect((await subscribeConfirm({ request: noBody, env })).status).toBe(400);
    expect(resend.calls.filter((c) => c.includes("/contacts"))).toEqual([]);
  });

  it("a Resend failure leaves the signup unconfirmed", async () => {
    const token = await signedUp();
    resend.failSegment = true;
    expect((await click(subscribeConfirm, "subscribe", token)).status).toBe(502);
    expect(row("release_signups").confirmed_at).toBeNull();
  });

  it("a second click does not add again", async () => {
    const token = await signedUp();
    await click(subscribeConfirm, "subscribe", token);
    resend.calls.length = 0;
    const res = await click(subscribeConfirm, "subscribe", token);
    expect(await res.text()).toContain("already confirmed");
    expect(resend.calls).toEqual([]);
  });
});

describe("REQ-2362 release box on the license form", () => {
  it("ticked: pending until the license link is clicked, then in the segment, with no second email", async () => {
    await post(register, { ...REG, releases: true });
    const lic = row("license_registrations");
    expect(row("release_signups")).toMatchObject({
      email: "ada@example.com",
      name: "Ada",
      license_token: lic.token,
      confirmed_at: null,
    });
    expect(resend.sent).toHaveLength(1); // the license confirmation only
    expect(resend.inSegment("ada@example.com")).toBe(false);

    const res = await click(registerConfirm, "register", lic.token as string);
    expect(res.status).toBe(200);
    expect(resend.inSegment("ada@example.com")).toBe(true);
    expect(row("release_signups").confirmed_at).not.toBeNull();
  });

  it("unticked: nothing is stored and the address never joins the segment", async () => {
    await post(register, REG);
    expect(db.prepare("SELECT count(*) c FROM release_signups").get()).toEqual({ c: 0 });
    await click(registerConfirm, "register", row("license_registrations").token as string);
    expect(resend.inSegment("ada@example.com")).toBe(false);
    expect(resend.calls.filter((c) => c.includes("/contacts"))).toEqual([]);
  });

  it("only a boolean true counts as ticked", async () => {
    await post(register, { ...REG, releases: "true" });
    expect(db.prepare("SELECT count(*) c FROM release_signups").get()).toEqual({ c: 0 });
  });

  it("a license link past 48 hours adds nothing to the segment", async () => {
    await post(register, { ...REG, releases: true });
    ageRow("license_registrations", 49);
    await click(registerConfirm, "register", row("license_registrations").token as string);
    expect(resend.inSegment("ada@example.com")).toBe(false);
  });

  it("a segment failure still confirms the license and reports the signup as failed", async () => {
    await post(register, { ...REG, releases: true });
    resend.failSegment = true;
    const res = await click(registerConfirm, "register", row("license_registrations").token as string);
    expect(res.status).toBe(502);
    expect(await res.text()).toContain("couldn't add you to release emails");
    expect(row("license_registrations").confirmed_at).not.toBeNull();
    expect(row("release_signups").confirmed_at).toBeNull();
  });
});

describe("REQ-2362 legacy signups", () => {
  it("no function writes or reads the legacy subscribers table, so old signups are never added", () => {
    for (const f of [
      "functions/api/subscribe.js",
      "functions/api/subscribe/confirm.js",
      "functions/api/register.js",
      "functions/api/register/confirm.js",
      "functions/_lib/releases.js",
    ]) {
      expect(readFileSync(path.join(SITE, f), "utf8"), f).not.toMatch(/\bsubscribers\b/);
    }
  });
});
