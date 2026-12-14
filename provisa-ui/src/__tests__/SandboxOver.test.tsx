// Copyright (c) 2026 Kenneth Stott
// Canary: 35f59e48-5fa7-47ab-86eb-8e935ca1acf6
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2006 (amended 2026-12-13): a live demo's visitor is never sent to the sign-in page. The address
// of a visitor's sandbox opened in a tab that does not hold its visit, and a visit whose sandbox has
// ended, show a page that offers the demo again. main.tsx itself is booted, at each address.
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { screen, waitFor } from "@testing-library/react";
import { declareBaseDomain } from "./declaredBaseDomain";

const left = vi.hoisted(() => ({ to: vi.fn(), signIn: vi.fn(), rendered: vi.fn() }));
vi.mock("../lib/crossSubdomainAuth", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../lib/crossSubdomainAuth")>()),
  returnTo: left.to,
  // An org's address with no session of its own: the trip to the control plane's sign-in, or the
  // login it holds there borrowed.
  establishOrgSubdomainSession: () => {
    left.signIn();
    return Promise.resolve(false);
  },
}));
vi.mock("../lib/firebase", () => ({
  installFirebaseTokenSync: vi.fn().mockResolvedValue(undefined),
  currentFirebaseToken: vi.fn().mockResolvedValue("firebase-login-token"),
  signOutFirebase: vi.fn().mockResolvedValue(undefined),
}));
vi.mock("../App.tsx", () => ({
  default: () => {
    left.rendered();
    return null;
  },
}));

const VISITORS = "sbx0123456789ab";
const NAMED = "sbxba9876543210";
const LOGIN = { provisa_token: "login-token", provisa_org: "acme", provisa_role: "org_admin" };
const SLOW = { timeout: 30000 };

const dom = (globalThis as unknown as { jsdom: { reconfigure(o: { url: string }): void } }).jsdom;
const startUrl = window.location.href;
const nativeFetch = window.fetch;

let asked: { path: string; headers: Headers }[];
let ended: boolean;
let status: number;

async function server(input: RequestInfo | URL, init?: RequestInit): Promise<Response> {
  const path = new URL(String(input instanceof Request ? input.url : input), window.location.href)
    .pathname;
  asked.push({ path, headers: new Headers(init?.headers) });
  if (!path.startsWith("/public/sandboxes/")) return new Response("{}", { status: 404 });
  const ofVisitors = path.endsWith(`/${VISITORS}`);
  const body = ofVisitors ? { demo: "retail", ended } : { demo: null, ended: false };
  return new Response(JSON.stringify(body), { status });
}

const addressAsks = () => asked.filter((a) => a.path.startsWith("/public/sandboxes/"));

async function boot(url: string): Promise<void> {
  dom.reconfigure({ url });
  await import("../main.tsx");
}

beforeEach(() => {
  vi.resetModules();
  vi.clearAllMocks();
  localStorage.clear();
  sessionStorage.clear();
  asked = [];
  ended = false;
  status = 200;
  document.body.innerHTML = '<div id="root"></div>';
  declareBaseDomain("provisa.dev");
  window.fetch = server as typeof fetch;
  vi.spyOn(console, "error").mockImplementation(() => undefined);
});

afterEach(() => {
  window.fetch = nativeFetch;
  declareBaseDomain(null);
  dom.reconfigure({ url: startUrl });
  localStorage.clear();
  sessionStorage.clear();
  vi.restoreAllMocks();
});

describe("a visitor's sandbox address, in a tab that does not hold its visit", () => {
  it.each([false, true])(
    "offers the demo again, and asks for no login (ended: %s)",
    async (over) => {
      ended = over;
      await boot(`https://${VISITORS}.provisa.dev/query`);
      (await screen.findByTestId("sandbox-over-open", {}, SLOW)).click();
      expect(left.to).toHaveBeenCalledWith("https://cloud.provisa.dev/demos/retail");
      expect(left.signIn).not.toHaveBeenCalled();
      expect(left.rendered).not.toHaveBeenCalled();
    },
    60000,
  );

  it("neither uses nor ends a login the browser holds", async () => {
    for (const [k, v] of Object.entries(LOGIN)) localStorage.setItem(k, v);
    await boot(`https://${VISITORS}.provisa.dev/`);
    (await screen.findByTestId("sandbox-over-open", {}, SLOW)).click();
    for (const [k, v] of Object.entries(LOGIN)) expect(localStorage.getItem(k)).toBe(v);
    expect(left.signIn).not.toHaveBeenCalled();
    for (const { headers } of asked) expect(headers.get("authorization")).toBeNull();
  }, 60000);

  it("takes the demo from the server, whatever the address says", async () => {
    await boot(`https://${VISITORS}.provisa.dev/?demo=other&next=https://evil.com#demo=other`);
    (await screen.findByTestId("sandbox-over-open", {}, SLOW)).click();
    expect(left.to).toHaveBeenCalledWith("https://cloud.provisa.dev/demos/retail");
  }, 60000);

  it("that the server could not be asked about is said, not turned into a sign-in", async () => {
    status = 503;
    await boot(`https://${VISITORS}.provisa.dev/`);
    await waitFor(
      () => expect(document.getElementById("root")).toHaveTextContent("failed to start"),
      SLOW,
    );
    expect(left.signIn).not.toHaveBeenCalled();
  }, 60000);
});

describe("a visit", () => {
  async function visit(): Promise<void> {
    const { startVisit, setStored } = await import("../lib/browserStorage");
    startVisit();
    setStored("provisa_token", "provisa_pat_visitor", { global: true });
    setStored("provisa_org", VISITORS, { global: true });
  }

  it("whose sandbox has ended offers the demo again, and ends only itself", async () => {
    for (const [k, v] of Object.entries(LOGIN)) localStorage.setItem(k, v);
    ended = true;
    await visit();
    await boot(`https://${VISITORS}.provisa.dev/query`);
    (await screen.findByTestId("sandbox-over-open", {}, SLOW)).click();
    expect(left.to).toHaveBeenCalledWith("https://cloud.provisa.dev/demos/retail");
    expect(sessionStorage.getItem("provisa_visitor")).toBeNull();
    for (const [k, v] of Object.entries(LOGIN)) expect(localStorage.getItem(k)).toBe(v);
    expect(left.signIn).not.toHaveBeenCalled();
    expect(left.rendered).not.toHaveBeenCalled();
  }, 60000);

  it("whose sandbox has ended, where no host names an org, opens the demo there", async () => {
    declareBaseDomain(null);
    ended = true;
    await visit();
    await boot("http://localhost:3000/query");
    (await screen.findByTestId("sandbox-over-open", {}, SLOW)).click();
    expect(left.to).toHaveBeenCalledWith("http://localhost:3000/demos/retail");
  }, 60000);

  it("whose sandbox is there opens the app", async () => {
    await visit();
    await boot(`https://${VISITORS}.provisa.dev/query`);
    await waitFor(() => expect(left.rendered).toHaveBeenCalled(), SLOW);
    expect(screen.queryByTestId("sandbox-over")).toBeNull();
  }, 60000);
});

describe("any other address", () => {
  it("of a person's own sandbox still borrows their login", async () => {
    await boot(`https://${NAMED}.provisa.dev/`);
    await waitFor(() => expect(left.signIn).toHaveBeenCalled(), SLOW);
    expect(screen.queryByTestId("sandbox-over")).toBeNull();
  }, 60000);

  it("of an ordinary org still borrows the login, and the server is asked nothing more", async () => {
    await boot("https://acme.provisa.dev/");
    await waitFor(() => expect(left.signIn).toHaveBeenCalled(), SLOW);
    expect(addressAsks()).toEqual([]);
  }, 60000);
});
