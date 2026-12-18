// Copyright (c) 2026 Kenneth Stott
// Canary: 9a3e7c15-62d4-4b80-b1f9-5e07d8a2c3b6
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// @vitest-environment jsdom

// REQ-2286: the Contact sales page's own script, run against its own markup. A submission posts
// the fields to /api/contact and the visitor sees a confirmation; a refusal shows the handler's
// words. fetch is stubbed, so nothing leaves the test.

import { describe, it, expect, beforeEach, afterEach, vi } from "vitest";
import { readFileSync } from "node:fs";
import path from "node:path";

const PAGE = readFileSync(path.resolve(__dirname, "../../../site/contact.html"), "utf8");

let posted: { url: string; body: Record<string, unknown> }[];
let reply: { status: number; body: unknown };
// The Turnstile widget's token: null until the visitor's check finishes.
let token: string | null;
let resets: number;

function mount() {
  const doc = new DOMParser().parseFromString(PAGE, "text/html");
  document.body.innerHTML = doc.body.innerHTML;
  // innerHTML does not run scripts; run the page's inline script as the browser would.
  const script = [...doc.querySelectorAll("script:not([src])")].map((s) => s.textContent).join("\n");
  new Function(script)();
  return document.getElementById("contact") as HTMLFormElement;
}

function fill(form: HTMLFormElement, values: Record<string, string>) {
  for (const [name, value] of Object.entries(values)) {
    (form.elements.namedItem(name) as HTMLInputElement).value = value;
  }
}

async function submit(form: HTMLFormElement) {
  form.dispatchEvent(new Event("submit", { cancelable: true }));
  await vi.waitFor(() => {
    expect(form.querySelector(".signup-status")!.textContent).not.toBe("");
  });
  return form.querySelector(".signup-status") as HTMLElement;
}

beforeEach(() => {
  posted = [];
  reply = { status: 200, body: { ok: true } };
  token = "turnstile-token";
  resets = 0;
  vi.stubGlobal("turnstile", {
    getResponse: (el: Element) => {
      expect(el.className).toBe("cf-turnstile");
      return token ?? undefined;
    },
    reset: () => {
      resets += 1;
    },
  });
  vi.stubGlobal("fetch", async (url: string, init: RequestInit) => {
    posted.push({ url, body: JSON.parse(String(init.body)) });
    return new Response(JSON.stringify(reply.body), { status: reply.status });
  });
});

afterEach(() => {
  vi.unstubAllGlobals();
  document.body.innerHTML = "";
});

describe("REQ-2286 Contact sales form", () => {
  it("posts the fields and shows a confirmation", async () => {
    const form = mount();
    fill(form, { name: " Ada ", email: "ada@example.com", company: "Acme", message: "Hello sales" });
    const status = await submit(form);

    expect(posted).toEqual([
      {
        url: "/api/contact",
        body: {
          name: "Ada",
          email: "ada@example.com",
          company: "Acme",
          message: "Hello sales",
          website: "",
          turnstile: "turnstile-token",
        },
      },
    ]);
    expect(status.className).toContain("is-ok");
    expect(status.textContent).toMatch(/Thanks/);
    // The form is cleared so a second click does not resend the same enquiry.
    expect((form.elements.namedItem("message") as HTMLTextAreaElement).value).toBe("");
    // A token is good for one check, so the widget fetches a fresh one.
    expect(resets).toBe(1);
  });

  it("posts nothing until the verification check has a token", async () => {
    token = null;
    const form = mount();
    fill(form, { name: "Ada", email: "ada@example.com", company: "", message: "Hello" });
    const status = await submit(form);

    expect(posted).toEqual([]);
    expect(status.className).toContain("is-error");
    expect(status.textContent).toMatch(/verification check/);
  });

  it("shows the handler's refusal and keeps what the visitor typed", async () => {
    reply = { status: 400, body: { error: "Please enter a valid email." } };
    const form = mount();
    fill(form, { name: "Ada", email: "nope", company: "", message: "Hello" });
    const status = await submit(form);

    expect(status.className).toContain("is-error");
    expect(status.textContent).toBe("Please enter a valid email.");
    expect((form.elements.namedItem("message") as HTMLTextAreaElement).value).toBe("Hello");
  });
});
