// Copyright (c) 2026 Kenneth Stott
// Canary: 2d7c5a1e-8f43-4b96-a0de-6c19f3b7e852
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1616, REQ-1348, REQ-1289: an invitation link followed to the control plane's sign-in page,
// through the whole app. Reported on cloud.provisa.dev 2026-12-13: a visitor whose browser already
// held a session lost the invitation, and every sign-in after it ended on sign-in again.
import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { render as rtlRender, screen, fireEvent, waitFor } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { I18nextProvider } from "react-i18next";
import i18n from "../i18n";
import { declareBaseDomain } from "./declaredBaseDomain";

const left = vi.hoisted(() => ({ to: vi.fn() }));
vi.mock("../lib/crossSubdomainAuth", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../lib/crossSubdomainAuth")>()),
  returnTo: left.to,
}));
vi.mock("../lib/firebase", () => ({
  signInWithGoogle: vi.fn().mockResolvedValue("google-token"),
  signInWithGithub: vi.fn(),
  signInWithMicrosoft: vi.fn(),
  signInWithEmailPassword: vi.fn(),
  registerWithEmailPassword: vi.fn().mockResolvedValue("new-account-token"),
  signOutFirebase: vi.fn().mockResolvedValue(undefined),
  currentFirebaseToken: vi.fn().mockResolvedValue(null),
  installFirebaseTokenSync: vi.fn().mockResolvedValue(undefined),
}));

import App from "../App";
import { signOutFirebase } from "../lib/firebase";

const TOKEN = "d3011ee8-01db-408c-ac79-10226898b649";
const HOME = "https://sandbox.provisa.dev/register";
const ARRIVAL = `https://cloud.provisa.dev/login?next=${encodeURIComponent(HOME)}&invite=${TOKEN}`;
const NO_INVITE = `https://cloud.provisa.dev/login?next=${encodeURIComponent(HOME)}`;

const dom = (globalThis as unknown as { jsdom: { reconfigure(o: { url: string }): void } }).jsdom;
const startUrl = window.location.href;

const ACME = { org_id: "acme", org_name: "Acme" };
const SANDBOX = { org_id: "sandbox", org_name: "Sandbox" };

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });

let memberships: { org_id: string; org_name: string }[];
let redeemAnswer: () => Response;
let redeemed: string[];
let unclaimed: boolean;
let provider: string;
let inviteInfo: () => Response;

/** The deployment, as a browser on the control plane's address is answered by it. */
async function server(input: RequestInfo | URL, init?: RequestInit): Promise<Response> {
  const path = new URL(String(input instanceof Request ? input.url : input), window.location.href)
    .pathname;
  if (path === "/setup/status")
    return json({
      needs_setup: false,
      demo_mode: false,
      auth_enabled: true,
      multitenancy: true,
      example_queries: [],
      named_demo: null,
      demo_tour: [],
    });
  if (path === "/auth/provider-type") return json({ provider });
  if (path === "/auth/bootstrap-status") return json({ unclaimed });
  if (path.startsWith("/public/invite-info/")) return inviteInfo();
  if (path === "/auth/me") {
    if (!localStorage.getItem("provisa_token")) return json({ detail: "no session" }, 401);
    return json({
      user_id: "u1",
      email: "kim@example.com",
      display_name: "Kim",
      given_name: null,
      family_name: null,
      dev_mode: false,
      billing: false,
      active_org_id: null,
      control_plane_id: "cp-1",
      org_memberships: memberships,
      assignments: [],
      env_capabilities: [],
      derived_roles: [],
    });
  }
  if (path === "/auth/redeem-invite") {
    redeemed.push((JSON.parse(String(init?.body)) as { token: string }).token);
    return redeemAnswer();
  }
  return json({ detail: "not stubbed" }, 404);
}

const seated = () => json({ user_id: "u1", org_id: "sandbox", role_id: "sandbox_user" });
const refused = () =>
  json({ detail: "Invalid or expired invite token", code: "auth.invalid_invite_token" }, 400);

function arrive(url: string, { signedIn }: { signedIn: boolean }) {
  dom.reconfigure({ url });
  if (signedIn) localStorage.setItem("provisa_token", "held-token");
  return rtlRender(
    <MantineProvider>
      <I18nextProvider i18n={i18n}>
        <App />
      </I18nextProvider>
    </MantineProvider>,
  );
}

beforeEach(() => {
  localStorage.clear();
  sessionStorage.clear();
  left.to.mockReset();
  vi.mocked(signOutFirebase).mockClear();
  memberships = [];
  redeemAnswer = seated;
  redeemed = [];
  unclaimed = false;
  provider = "firebase";
  inviteInfo = () =>
    json({ token: TOKEN, ...SANDBOX, role_id: "sandbox_user", valid: true, demo: null });
  declareBaseDomain("provisa.dev");
  vi.stubGlobal("fetch", vi.fn(server));
  vi.spyOn(console, "error").mockImplementation(() => undefined);
  vi.spyOn(console, "log").mockImplementation(() => undefined);
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  declareBaseDomain(null);
  dom.reconfigure({ url: startUrl });
  localStorage.clear();
});

const SLOW = { timeout: 30000 };

describe("an invitation followed to the control plane", () => {
  it("signed out: is redeemed by the sign-in, which then enters the org", async () => {
    arrive(ARRIVAL, { signedIn: false });
    fireEvent.click(await screen.findByTestId("firebase-signin-button", {}, SLOW));
    await waitFor(() => expect(left.to).toHaveBeenCalledWith(HOME));
    expect(redeemed).toEqual([TOKEN]);
  }, 60000);

  it("a new email account: is redeemed by the registration, which then enters the org", async () => {
    arrive(ARRIVAL, { signedIn: false });
    fireEvent.click(await screen.findByTestId("firebase-email-disclosure", {}, SLOW));
    for (const [field, value] of [
      ["firebase-email-input", "kim@example.com"],
      ["firebase-password-input", "s3cret-pass"],
      ["firebase-confirm-password-input", "s3cret-pass"],
    ])
      fireEvent.change(screen.getByTestId(field), { target: { value } });
    fireEvent.click(screen.getByTestId("firebase-email-submit"));
    await waitFor(() => expect(left.to).toHaveBeenCalledWith(HOME));
    expect(localStorage.getItem("provisa_token")).toBe("new-account-token");
    expect(redeemed).toEqual([TOKEN]);
  }, 60000);

  it("signed in and not a member: is redeemed at once, with no second sign-in", async () => {
    memberships = [ACME];
    arrive(ARRIVAL, { signedIn: true });
    await waitFor(() => expect(left.to).toHaveBeenCalledWith(HOME), SLOW);
    expect(redeemed).toEqual([TOKEN]);
    expect(localStorage.getItem("provisa_pending_invite")).toBeNull();
    expect(screen.queryByTestId("firebase-signin-button")).toBeNull();
  }, 60000);

  it("signed in and already a member: enters the org, whether or not the link is spent", async () => {
    memberships = [ACME, SANDBOX];
    redeemAnswer = refused;
    arrive(ARRIVAL, { signedIn: true });
    await waitFor(() => expect(left.to).toHaveBeenCalledWith(HOME), SLOW);
    expect(screen.queryByTestId("arrival-notice")).toBeNull();
  }, 60000);

  it("refused: says so once, naming the account, and does not try the link again", async () => {
    memberships = [ACME];
    redeemAnswer = refused;
    const first = arrive(ARRIVAL, { signedIn: true });
    expect(await screen.findByTestId("arrival-notice", {}, SLOW)).toHaveTextContent(
      "no longer valid",
    );
    expect(screen.getByTestId("arrival-account")).toHaveTextContent("kim@example.com");
    expect(redeemed).toEqual([TOKEN]);
    expect(left.to).not.toHaveBeenCalled();
    // The refused link is gone from the address too: a reload says nothing of it.
    expect(window.location.search).not.toContain("invite=");
    first.unmount();
    arrive(window.location.href, { signedIn: true });
    expect(await screen.findByTestId("arrival-account", {}, SLOW)).toBeInTheDocument();
    expect(screen.queryByTestId("arrival-notice")).toBeNull();
    expect(redeemed).toEqual([TOKEN]);
  }, 60000);

  it("issued by this account, not a member: says why, and the link is dropped", async () => {
    redeemAnswer = () =>
      json(
        {
          detail: "You cannot redeem an invitation you issued yourself",
          code: "auth.self_invite_redemption",
        },
        403,
      );
    arrive(ARRIVAL, { signedIn: true });
    expect(await screen.findByTestId("arrival-notice", {}, SLOW)).toHaveTextContent(
      "issued yourself",
    );
    expect(localStorage.getItem("provisa_pending_invite")).toBeNull();
  }, 60000);

  it("not answered: keeps the invitation and offers another try", async () => {
    redeemAnswer = () => json({ detail: "Internal Server Error" }, 500);
    arrive(ARRIVAL, { signedIn: true });
    expect(await screen.findByTestId("arrival-retry", {}, SLOW)).toBeInTheDocument();
    expect(window.location.search).toContain(`invite=${TOKEN}`);
  }, 60000);

  it("yields to the first-login notice while nobody administers the deployment", async () => {
    unclaimed = true;
    arrive(ARRIVAL, { signedIn: true });
    expect(await screen.findByTestId("first-login-notice", {}, SLOW)).toBeInTheDocument();
    expect(redeemed).toEqual([]);
  }, 60000);
});

// Reported on cloud.provisa.dev 2026-12-13: the sign-in page said nothing of an invitation the
// server does not know.
describe("an invitation the server refuses, followed signed out", () => {
  const dead = (status: number, code: string, detail: string) => () =>
    json({ detail, code }, status);
  const REGISTER = `https://cloud.provisa.dev/register?invite=${TOKEN}`;

  it.each([
    [404, "auth.invite_not_found", "Invite not found"],
    [410, "auth.invite_already_used", "Invite already used"],
    [410, "auth.invite_expired", "Invite expired"],
  ])(
    "%i %s: is said above the sign-in buttons, with whom to ask",
    async (status, code, said) => {
      inviteInfo = dead(status, code, said);
      arrive(REGISTER, { signedIn: false });
      const notice = await screen.findByTestId("invite-error", {}, SLOW);
      expect(notice).toHaveTextContent(said);
      expect(notice).toHaveTextContent("Ask the person who invited you for a new invitation");
      const button = screen.getByTestId("firebase-signin-button");
      expect(
        notice.compareDocumentPosition(button) & Node.DOCUMENT_POSITION_FOLLOWING,
      ).toBeTruthy();
    },
    60000,
  );

  it("sign-in still works, at the first try and without the invitation", async () => {
    inviteInfo = dead(404, "auth.invite_not_found", "Invite not found");
    redeemAnswer = refused;
    arrive(ARRIVAL, { signedIn: false });
    await screen.findByTestId("invite-error", {}, SLOW);
    expect(localStorage.getItem("provisa_pending_invite")).toBeNull();
    fireEvent.click(screen.getByTestId("firebase-signin-button"));
    await waitFor(() => expect(left.to).toHaveBeenCalledWith(HOME));
    expect(redeemed).toEqual([]);
  }, 60000);

  it.each([
    ["basic", "login-button"],
    ["saml", "saml-signin-button"],
  ])(
    "is said on the %s sign-in too",
    async (kind, signIn) => {
      provider = kind;
      inviteInfo = dead(410, "auth.invite_expired", "Invite expired");
      arrive(REGISTER, { signedIn: false });
      expect(await screen.findByTestId("invite-error", {}, SLOW)).toHaveTextContent(
        "Invite expired",
      );
      expect(screen.getByTestId(signIn)).toBeInTheDocument();
    },
    60000,
  );

  it("not answered: says the lookup failed, and keeps the invitation", async () => {
    inviteInfo = () => json({}, 500);
    arrive(REGISTER, { signedIn: false });
    const notice = await screen.findByTestId("invite-error", {}, SLOW);
    expect(notice).toHaveTextContent("500");
    expect(notice).not.toHaveTextContent("Ask the person who invited you");
    expect(localStorage.getItem("provisa_pending_invite")).toBe(TOKEN);
  }, 60000);
});

describe("an account sent back from an org it is not a member of, with no invitation", () => {
  it("is told which account is signed in, and offered its own organization and another account", async () => {
    memberships = [ACME];
    arrive(NO_INVITE, { signedIn: true });
    expect(await screen.findByTestId("arrival-account", {}, SLOW)).toHaveTextContent(
      "kim@example.com",
    );
    expect(screen.getByRole("heading", { name: /not a member of sandbox/ })).toBeInTheDocument();
    expect(screen.getByTestId("arrival-own-org")).toBeInTheDocument();
    expect(screen.queryByTestId("firebase-signin-button")).toBeNull();
    expect(left.to).not.toHaveBeenCalled();

    fireEvent.click(screen.getByTestId("arrival-other-account"));
    // Signed out, and back on this address: the next account is still returned to the org.
    await waitFor(() => expect(left.to).toHaveBeenCalledWith(NO_INVITE));
    expect(signOutFirebase).toHaveBeenCalled();
    expect(localStorage.getItem("provisa_token")).toBeNull();
  }, 60000);

  it("is offered no organization when it has none", async () => {
    arrive(NO_INVITE, { signedIn: true });
    expect(await screen.findByTestId("arrival-other-account", {}, SLOW)).toBeInTheDocument();
    expect(screen.queryByTestId("arrival-own-org")).toBeNull();
  }, 60000);

  it("is not covered by the select-an-org prompt when it belongs to several", async () => {
    memberships = [ACME, { org_id: "globex", org_name: "Globex" }];
    arrive(NO_INVITE, { signedIn: true });
    expect(await screen.findByTestId("arrival-account", {}, SLOW)).toBeInTheDocument();
    expect(screen.queryByText("Acme")).toBeNull();
  }, 60000);
});
