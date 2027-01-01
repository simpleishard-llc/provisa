// Copyright (c) 2026 Kenneth Stott
// Canary: e766ab5d-bb18-4c77-b629-4a04c14bd9ab
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2006 (amended 2026-12-13): the public site's "Use your own data" link carries the
// deployment's public invite. It opens a visitor's sandbox with no account, whatever login the
// browser holds; every other invitation still goes to an account. main.tsx itself is booted.
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { waitFor } from "@testing-library/react";
import { declareBaseDomain } from "./declaredBaseDomain";

const left = vi.hoisted(() => ({ to: vi.fn(), signIn: vi.fn(), rendered: vi.fn() }));
vi.mock("../lib/crossSubdomainAuth", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../lib/crossSubdomainAuth")>()),
  returnTo: left.to,
  // An org's address with no session of its own: the trip to the control plane's sign-in.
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

const PUBLIC = "eca0374b-fce8-45bd-8347-5f9d6e7931c3";
const OTHER = "d3011ee8-01db-408c-ac79-10226898b649";
const SANDBOX = "https://cloud.provisa.dev/demos/starthere?for=own-data&from=direct";
const SITE_LINK = `https://sandbox.provisa.dev/register?invite=${PUBLIC}`;

const dom = (globalThis as unknown as { jsdom: { reconfigure(o: { url: string }): void } }).jsdom;
const startUrl = window.location.href;
const nativeFetch = window.fetch;

let asked: { path: string; headers: Headers }[];
let inviteStatus: number;

async function server(input: RequestInfo | URL, init?: RequestInit): Promise<Response> {
  const path = new URL(String(input instanceof Request ? input.url : input), window.location.href)
    .pathname;
  asked.push({ path, headers: new Headers(init?.headers) });
  if (!path.startsWith("/public/invite-info/")) return new Response("{}", { status: 404 });
  const token = path.split("/").at(-1);
  const demo = token === PUBLIC ? "starthere" : null;
  return new Response(JSON.stringify({ token, org_id: "sandbox", valid: true, demo }), {
    status: inviteStatus,
  });
}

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
  inviteStatus = 200;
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

const SLOW = { timeout: 30000 };

describe("the public sandbox invite", () => {
  it("with no session: opens a sandbox, and no sign-in", async () => {
    await boot(SITE_LINK);
    await waitFor(() => expect(left.to).toHaveBeenCalledWith(SANDBOX), SLOW);
    expect(left.signIn).not.toHaveBeenCalled();
    expect(left.rendered).not.toHaveBeenCalled();
    expect(localStorage.getItem("provisa_pending_invite")).toBeNull();
  }, 60000);

  it.each(["sandbox", "acme"])(
    "with a live session acting in %s: opens a sandbox and leaves the login as it was",
    async (org) => {
      const login = { provisa_token: "login-token", provisa_org: org, provisa_role: "org_admin" };
      for (const [k, v] of Object.entries(login)) localStorage.setItem(k, v);
      await boot(`https://cloud.provisa.dev/login?invite=${PUBLIC}`);
      await waitFor(() => expect(left.to).toHaveBeenCalledWith(SANDBOX), SLOW);
      for (const [k, v] of Object.entries(login)) expect(localStorage.getItem(k)).toBe(v);
      expect(asked.map((a) => a.path)).not.toContain("/auth/redeem-invite");
      // The login is not sent: the link is opened as nobody.
      for (const { headers } of asked) expect(headers.get("authorization")).toBeNull();
    },
    60000,
  );

  it("opened again in a visitor's own tab: opens another sandbox", async () => {
    sessionStorage.clear();
    const { startVisit, setStored } = await import("../lib/browserStorage");
    startVisit();
    setStored("provisa_token", "provisa_pat_visitor", { global: true });
    await boot(SITE_LINK);
    await waitFor(() => expect(left.to).toHaveBeenCalledWith(SANDBOX), SLOW);
    expect(left.signIn).not.toHaveBeenCalled();
  }, 60000);

  it("on a deployment with one address: opens the sandbox there", async () => {
    declareBaseDomain(null);
    await boot(`http://localhost:3000/register?invite=${PUBLIC}`);
    await waitFor(
      () =>
        expect(left.to).toHaveBeenCalledWith(
          "http://localhost:3000/demos/starthere?for=own-data&from=direct",
        ),
      SLOW,
    );
  }, 60000);

  it("that could not be looked up is said, not turned into a sign-in", async () => {
    inviteStatus = 503;
    await boot(SITE_LINK);
    await waitFor(
      () => expect(document.getElementById("root")).toHaveTextContent("failed to start"),
      SLOW,
    );
    expect(left.signIn).not.toHaveBeenCalled();
  }, 60000);
});

describe("any other invitation", () => {
  it("still goes to an account's sign-in", async () => {
    await boot(`https://acme.provisa.dev/register?invite=${OTHER}`);
    await waitFor(() => expect(left.signIn).toHaveBeenCalled(), SLOW);
    expect(left.to).not.toHaveBeenCalled();
  }, 60000);

  it("the server refuses still reaches the sign-in page, which says so", async () => {
    inviteStatus = 410;
    await boot(`https://cloud.provisa.dev/login?invite=${OTHER}`);
    await waitFor(() => expect(left.rendered).toHaveBeenCalled(), SLOW);
    expect(left.to).not.toHaveBeenCalled();
  }, 60000);
});
