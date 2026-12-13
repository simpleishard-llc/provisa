// Copyright (c) 2026 Kenneth Stott
// Canary: 9b41c7de-3a05-4f62-8d19-71ce4a20f5b3
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1616: an invitation has to survive the provider round trip to be redeemable at all — there is
// no bearer to redeem it with until sign-in returns, and between the click on the link and that
// return the token lives in nothing but the address bar. These tests hold the two ends: the login
// page writes the token down the moment it sees it and redeems from that memory rather than from
// this tab's query, and the onboarding page — where a member of nothing is routed — spends an
// invitation that was never redeemed instead of asking someone who followed a link to type it.
import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import type { ReactElement } from "react";
import { render, screen, fireEvent, waitFor } from "../test-utils/render";
import { LoginPage } from "../pages/LoginPage";
import { OnboardOrgPage } from "../pages/OnboardOrgPage";
import { forgetInvite, pendingInvite, rememberInvite } from "../lib/pendingInvite";

const renderRouted = (ui: ReactElement) => render(ui);

vi.mock("../api/admin", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api/admin")>()),
  fetchProviderType: vi.fn().mockResolvedValue("firebase"),
  fetchBootstrapStatus: vi.fn().mockResolvedValue(false),
  claimBootstrap: vi.fn().mockResolvedValue(true),
  fetchInviteInfo: vi.fn(),
  redeemInvite: vi.fn(),
  createOrg: vi.fn(),
  fetchOrgStatus: vi.fn(),
  fetchMyInvites: vi.fn().mockResolvedValue([]),
  fetchAutoJoinOffers: vi.fn().mockResolvedValue([]),
  acceptAutoJoin: vi.fn(),
  declineAutoJoin: vi.fn(),
}));
vi.mock("../api/billing", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api/billing")>()),
  fetchMyReservation: vi.fn().mockResolvedValue(null),
  fetchCatalog: vi.fn(),
}));
vi.mock("../lib/firebase", () => ({
  signInWithGoogle: vi.fn().mockResolvedValue("firebase-id-token"),
  signInWithGithub: vi.fn(),
  signInWithMicrosoft: vi.fn(),
  signInWithEmailPassword: vi.fn(),
  registerWithEmailPassword: vi.fn(),
}));

const navigate = vi.fn();
vi.mock("react-router-dom", async (importOriginal) => ({
  ...(await importOriginal<typeof import("react-router-dom")>()),
  useNavigate: () => navigate,
}));

const mockAuth = {
  billing: false,
  email: "visitor@example.com",
  selectOrg: vi.fn(),
  refresh: vi.fn(),
};
vi.mock("../context/AuthContext", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../context/AuthContext")>()),
  useAuth: () => mockAuth,
}));

import {
  claimBootstrap,
  fetchBootstrapStatus,
  fetchInviteInfo,
  fetchProviderType,
  InviteRefusedError,
  redeemInvite,
} from "../api/admin";
import { registerWithEmailPassword } from "../lib/firebase";

const mockInviteInfo = vi.mocked(fetchInviteInfo);
const mockProviderType = vi.mocked(fetchProviderType);
const mockRedeem = vi.mocked(redeemInvite);
const mockBootstrapStatus = vi.mocked(fetchBootstrapStatus);
const mockClaim = vi.mocked(claimBootstrap);
const mockRegister = vi.mocked(registerWithEmailPassword);

const TOKEN = "d3011ee8-01db-408c-ac79-10226898b649";

const setQuery = (search: string) => window.history.replaceState({}, "", `/login${search}`);

beforeEach(() => {
  vi.clearAllMocks();
  forgetInvite();
  setQuery("");
  mockProviderType.mockResolvedValue("firebase");
  mockBootstrapStatus.mockResolvedValue(false);
  mockClaim.mockResolvedValue(true);
  mockInviteInfo.mockResolvedValue({
    token: TOKEN,
    org_id: "sandbox",
    org_name: "Sandbox",
    role_id: "sandbox_user",
    valid: true,
    demo: null,
  });
});

afterEach(() => {
  forgetInvite();
  localStorage.removeItem("provisa_token");
  setQuery("");
});

describe("REQ-1616 an invitation kept until it is redeemed", () => {
  it("writes down a token the login page sees in the address bar", async () => {
    setQuery(`?invite=${TOKEN}`);
    renderRouted(<LoginPage onLoginSuccess={vi.fn()} authDisabled={false} />);

    await waitFor(() => expect(pendingInvite()).toBe(TOKEN));
  });

  it("redeems the remembered token when the query string no longer carries it", async () => {
    // The state an org-subdomain bounce or a second tab leaves behind: the account is about to
    // exist, the invitation is in hand, and this tab's URL says nothing about it.
    rememberInvite(TOKEN);
    mockRedeem.mockResolvedValue({
      user_id: "visitor",
      org_id: "sandbox",
      role_id: "sandbox_user",
    });
    renderRouted(<LoginPage onLoginSuccess={vi.fn()} authDisabled={false} />);

    fireEvent.click(await screen.findByTestId("firebase-signin-button"));

    await waitFor(() => expect(mockRedeem).toHaveBeenCalledWith(TOKEN));
    await waitFor(() => expect(pendingInvite()).toBeNull());
  });

  it("keeps the token when redemption fails, so the visitor is not left holding nothing", async () => {
    rememberInvite(TOKEN);
    mockRedeem.mockRejectedValue(new Error("Internal Server Error"));
    renderRouted(<LoginPage onLoginSuccess={vi.fn()} authDisabled={false} />);

    fireEvent.click(await screen.findByTestId("firebase-signin-button"));

    await waitFor(() => expect(mockRedeem).toHaveBeenCalledWith(TOKEN));
    expect(pendingInvite()).toBe(TOKEN);
  });

  it("signs in with no redemption at all when no invitation is held", async () => {
    const onLoginSuccess = vi.fn();
    renderRouted(<LoginPage onLoginSuccess={onLoginSuccess} authDisabled={false} />);

    fireEvent.click(await screen.findByTestId("firebase-signin-button"));

    await waitFor(() => expect(onLoginSuccess).toHaveBeenCalledWith("firebase-id-token"));
    expect(mockRedeem).not.toHaveBeenCalled();
  });
});

describe("REQ-1616 onboarding spends an invitation that went unredeemed", () => {
  it("redeems the held invitation on arrival and enters the org", async () => {
    rememberInvite(TOKEN);
    mockRedeem.mockResolvedValue({
      user_id: "visitor",
      org_id: "sandbox",
      role_id: "sandbox_user",
    });

    render(<OnboardOrgPage />);

    await waitFor(() => expect(mockRedeem).toHaveBeenCalledWith(TOKEN));
    expect(mockRedeem).toHaveBeenCalledTimes(1);
    await waitFor(() => expect(mockAuth.selectOrg).toHaveBeenCalledWith("sandbox"));
  });

  it("attempts a held invitation once, so a refusal is not replayed on every render", async () => {
    rememberInvite(TOKEN);
    mockRedeem.mockRejectedValue(new Error("Invite already used"));

    render(<OnboardOrgPage />);

    await waitFor(() =>
      expect(screen.getByTestId("onboard-org-error")).toHaveTextContent("Invite already used"),
    );
    expect(mockRedeem).toHaveBeenCalledTimes(1);
    expect(pendingInvite()).toBeNull();
  });

  it("leaves the refused token in the field, so retrying is a click and not a lost link", async () => {
    rememberInvite(TOKEN);
    mockRedeem.mockRejectedValue(new Error("Invite already used"));

    render(<OnboardOrgPage />);

    await waitFor(() => expect(screen.getByTestId("onboard-org-invite")).toHaveValue(TOKEN));
  });

  it("opens on org creation and asks for a token as before when none is held", async () => {
    render(<OnboardOrgPage />);

    expect(await screen.findByLabelText("Join with an invite")).not.toBeChecked();
    expect(screen.queryByTestId("onboard-org-invite")).not.toBeInTheDocument();
    expect(mockRedeem).not.toHaveBeenCalled();
  });
});

// Found on cloud.provisa.dev after a reset deleted every account and invite: the browser still held
// an invitation from before it, and the first sign-in -- the one claiming platform admin -- was
// refused with "Invalid or expired invite token" on every attempt.
describe("REQ-1616 an invitation left over from before a reset", () => {
  const registerByEmail = async () => {
    fireEvent.click(await screen.findByTestId("firebase-email-disclosure"));
    fireEvent.click(screen.getByTestId("firebase-email-toggle"));
    fireEvent.change(screen.getByTestId("firebase-email-input"), {
      target: { value: "admin@example.com" },
    });
    fireEvent.change(screen.getByTestId("firebase-password-input"), {
      target: { value: "s3cret-pass" },
    });
    fireEvent.change(screen.getByTestId("firebase-confirm-password-input"), {
      target: { value: "s3cret-pass" },
    });
    fireEvent.click(screen.getByTestId("firebase-email-submit"));
  };

  it("does not stop a first-login email claim, and is dropped", async () => {
    rememberInvite(TOKEN);
    mockBootstrapStatus.mockResolvedValue(true);
    mockRegister.mockResolvedValue("firebase-id-token");
    mockRedeem.mockRejectedValue(new InviteRefusedError("Invalid or expired invite token"));
    const onLoginSuccess = vi.fn();
    renderRouted(<LoginPage onLoginSuccess={onLoginSuccess} authDisabled={false} />);
    await screen.findByTestId("first-login-notice");

    await registerByEmail();

    await waitFor(() => expect(onLoginSuccess).toHaveBeenCalledWith("firebase-id-token"));
    expect(mockClaim).toHaveBeenCalledTimes(1);
    expect(mockRedeem).not.toHaveBeenCalled();
    expect(pendingInvite()).toBeNull();
  });

  it("does not stop a first-login provider claim, and is dropped", async () => {
    rememberInvite(TOKEN);
    mockBootstrapStatus.mockResolvedValue(true);
    mockRedeem.mockRejectedValue(new InviteRefusedError("Invalid or expired invite token"));
    const onLoginSuccess = vi.fn();
    renderRouted(<LoginPage onLoginSuccess={onLoginSuccess} authDisabled={false} />);
    await screen.findByTestId("first-login-notice");

    fireEvent.click(screen.getByTestId("firebase-signin-button"));

    await waitFor(() => expect(onLoginSuccess).toHaveBeenCalledWith("firebase-id-token"));
    expect(mockClaim).toHaveBeenCalledTimes(1);
    expect(mockRedeem).not.toHaveBeenCalled();
    expect(pendingInvite()).toBeNull();
  });

  it("is dropped when the server refuses it, the visitor is told, and the next attempt signs in", async () => {
    rememberInvite(TOKEN);
    mockRedeem.mockRejectedValue(new InviteRefusedError("Invalid or expired invite token"));
    const onLoginSuccess = vi.fn();
    renderRouted(<LoginPage onLoginSuccess={onLoginSuccess} authDisabled={false} />);

    fireEvent.click(await screen.findByTestId("firebase-signin-button"));

    expect(await screen.findByTestId("login-error")).toHaveTextContent(
      "That invitation link is no longer valid",
    );
    expect(pendingInvite()).toBeNull();
    expect(onLoginSuccess).not.toHaveBeenCalled();

    fireEvent.click(screen.getByTestId("firebase-signin-button"));

    await waitFor(() => expect(onLoginSuccess).toHaveBeenCalledWith("firebase-id-token"));
    expect(mockRedeem).toHaveBeenCalledTimes(1);
  });
});
