// Copyright (c) 2026 Kenneth Stott
// Canary: 6b0a1c74-3d5e-4a1f-9c2b-7e84d05f1a63
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1286: an unresolved identity is not one state. A 5xx from /auth/me means the deployment
// failed to answer; reporting that as "this account has no access" states an access decision that
// was never made and tells the user to go get an invitation that would not help. Only 401/403 is
// an access answer. A resolved identity with no org memberships continues to onboarding.
//
// Driven through the real AuthProvider with /auth/me stubbed, not a mocked AuthContext module: the
// gate's whole job is to read provider state that the provider itself computes, and the vitest pool
// shares one module registry across files, so mocking AuthContext here decided what OTHER files saw
// as well.
import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { useState } from "react";
import { render, screen, waitFor } from "../test-utils/render";
import { OnboardGate } from "../components/OnboardGate";
import { AuthProvider, useAuth } from "../context/AuthContext";
import { endVisit, setStored, startVisit, visitorActive } from "../lib/browserStorage";
import { storedToken } from "../lib/sessionToken";

vi.mock("../api/admin", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../api/admin")>();
  return { ...actual, fetchMe: vi.fn(), fetchBootstrapStatus: vi.fn() };
});
// Spread the real module: vmThreads + fileParallelism:false share one module registry, so a
// replace-everything factory here leaks into other test files and strips the hooks they render
// against (a TablesPage test saw useTables become undefined).
vi.mock("../hooks/useAdminQueries", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../hooks/useAdminQueries")>()),
  // REQ-1337: the gate resolves the assigned role ids to the RIGHTS those roles carry, so the roles
  // registry must be populated for a control-plane assignment to mean anything. platform_admin's
  // seeded capability list (provisa/core/schema.sql) is what is mirrored here — `cross_org` is the
  // right the gate reads.
  useRoles: () => ({
    refetch: vi.fn().mockResolvedValue({
      data: {
        roles: [
          {
            id: "platform_admin",
            capabilities: ["platform_settings", "cross_org"],
            effectiveCapabilities: ["platform_settings", "cross_org"],
            demonstrated: [],
            domain_access: ["*"],
          },
        ],
      },
    }),
  }),
  useDomains: () => ({ refetch: vi.fn().mockResolvedValue({ data: { domains: [] } }) }),
}));
// The Firebase SDK's own session outlives localStorage: dropping `provisa_token` alone leaves it able
// to mint a fresh bearer for every request (lib/authFetch currentBearer). Spied so the gate's exits
// can be held to ending it.
vi.mock("../lib/firebase", () => ({
  signOutFirebase: vi.fn().mockResolvedValue(undefined),
  currentFirebaseToken: vi.fn().mockResolvedValue(null),
}));
const controlPlane = vi.hoisted(() => ({ login: vi.fn() }));
vi.mock("../lib/crossSubdomainAuth", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../lib/crossSubdomainAuth")>()),
  redirectToControlPlaneLogin: controlPlane.login,
}));
const { fetchSandboxAddress } = vi.hoisted(() => ({ fetchSandboxAddress: vi.fn() }));
vi.mock("../api/demoSandbox", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api/demoSandbox")>()),
  fetchSandboxAddress,
}));
vi.mock("../pages/OnboardOrgPage", () => ({
  OnboardOrgPage: () => <div data-testid="onboard-org-page" />,
}));

import { AuthMeError, fetchBootstrapStatus, fetchMe } from "../api/admin";
import { signOutFirebase } from "../lib/firebase";
import { declareBaseDomain } from "./declaredBaseDomain";
import { noteOrgSelectionRefusal, orgSelectionRequired } from "../lib/orgSelection";
const mockSignOutFirebase = vi.mocked(signOutFirebase);
const mockFetchMe = vi.mocked(fetchMe);
const mockBootstrapStatus = vi.mocked(fetchBootstrapStatus);

type Identity = {
  userId: string;
  orgMemberships?: { org_id: string; org_name: string }[];
  assignments?: { role_id: string; domain_id: string }[];
};

// The whole of /auth/me's answer, typed: a field the server sends is never left out of a stand-in,
// as a mock missing env_capabilities once crashed onboarding ("envCapabilities is not iterable").
function identity({
  userId,
  orgMemberships = [],
  assignments = [],
}: Identity): Awaited<ReturnType<typeof fetchMe>> {
  return {
    user_id: userId,
    email: null,
    display_name: null,
    given_name: null,
    family_name: null,
    picture: null,
    dev_mode: false,
    billing: false,
    active_org_id: null,
    control_plane_id: "cp-1",
    assignments,
    org_memberships: orgMemberships,
    // A member-less user owns no environment and holds no derived role: empty, never absent.
    env_capabilities: [],
    derived_roles: [],
  };
}

function resolvesTo(spec: Identity) {
  mockFetchMe.mockResolvedValue(identity(spec));
}

function renderGate(onSessionExpired: () => void = vi.fn()) {
  return render(
    <AuthProvider authEnabled authSettled>
      <OnboardGate onSessionExpired={onSessionExpired}>
        <div data-testid="app-shell" />
      </OnboardGate>
    </AuthProvider>,
  );
}

describe("OnboardGate", () => {
  beforeEach(() => {
    mockFetchMe.mockReset();
    mockBootstrapStatus.mockReset();
    // Default for these cases: the deployment already has a platform administrator, so the
    // first-login path (REQ-1292) is not what is under test here.
    mockBootstrapStatus.mockResolvedValue(false);
    localStorage.setItem("provisa_token", "tok");
  });

  it("shows a server-unavailable retry screen when /auth/me 500s", async () => {
    mockFetchMe.mockRejectedValue(new AuthMeError(500));
    renderGate();
    expect(await screen.findByTestId("identity-unavailable")).toBeInTheDocument();
    expect(screen.queryByTestId("no-account")).not.toBeInTheDocument();
  });

  it("treats an unreachable server (status 0) as unavailable, not as denied access", async () => {
    mockFetchMe.mockRejectedValue(new AuthMeError(0));
    renderGate();
    expect(await screen.findByTestId("identity-unavailable")).toBeInTheDocument();
  });

  // REQ-1289: a rejected credential is not a destination. There is nothing to decide on a "no
  // access" panel, and on a deployment with no administrator yet its advice — ask an administrator
  // for an invitation — names somebody who does not exist. Drop the stale token and go to sign-in.
  it.each([401, 403])(
    "sends a rejected credential (%i) back to sign-in, not a dead end",
    async (status) => {
      const onSessionExpired = vi.fn();
      mockFetchMe.mockRejectedValue(new AuthMeError(status));
      mockSignOutFirebase.mockClear();
      renderGate(onSessionExpired);
      await waitFor(() => expect(onSessionExpired).toHaveBeenCalled());
      expect(localStorage.getItem("provisa_token")).toBeNull();
      // A credential the deployment refuses is not one the SDK may keep re-minting either.
      expect(mockSignOutFirebase).toHaveBeenCalled();
      expect(screen.queryByTestId("no-account")).not.toBeInTheDocument();
      expect(screen.queryByTestId("identity-unavailable")).not.toBeInTheDocument();
      expect(screen.queryByTestId("app-shell")).not.toBeInTheDocument();
    },
  );

  it("routes a resolved identity with no org memberships to org onboarding", async () => {
    resolvesTo({ userId: "u1" });
    renderGate();
    expect(await screen.findByTestId("onboard-org-page")).toBeInTheDocument();
  });

  // REQ-1337: what lets this identity through is the `cross_org` RIGHT its assigned role carries
  // (see the roles mock above), not the role id. With a role that carries no such right this passed
  // only transiently — the shell renders while the identity is still loading, so findBy resolved on
  // the first tick and the gate flipped to onboarding immediately after. The settled state is
  // asserted below, after the bootstrap lands.
  it("lets a control-plane principal with no memberships through to the shell", async () => {
    resolvesTo({ userId: "u1", assignments: [{ role_id: "platform_admin", domain_id: "*" }] });
    renderGate();
    await waitFor(() => expect(mockBootstrapStatus).toHaveBeenCalled());
    expect(await screen.findByTestId("app-shell")).toBeInTheDocument();
    expect(screen.queryByTestId("onboard-org-page")).not.toBeInTheDocument();
  });

  it("lets an org member through to the shell", async () => {
    resolvesTo({ userId: "u1", orgMemberships: [{ org_id: "acme", org_name: "Acme" }] });
    renderGate();
    expect(await screen.findByTestId("app-shell")).toBeInTheDocument();
  });
});

// REQ-1291: AuthProvider outlives the login page. It resolved identity once, at mount, when the
// visitor was unauthenticated — and never again. Signing in stored a token but left userId null, so
// the gate above read the fresh token as a rejected credential, deleted it, and sent the user back
// to sign-in. Every subsequent sign-in did the same: an unbreakable loop, and the exact symptom
// reported after claiming the platform-admin slot.
function CurrentIdentity() {
  const { userId, loading } = useAuth();
  return <div data-testid="identity">{loading ? "loading" : (userId ?? "anonymous")}</div>;
}

/** App's shape: one authVersion counter shared by the login callback and the provider. */
function SignInHarness({ children }: { children: React.ReactNode }) {
  const [authVersion, setAuthVersion] = useState(0);
  return (
    <AuthProvider authEnabled authSettled authVersion={authVersion}>
      <button
        data-testid="sign-in"
        onClick={() => {
          localStorage.setItem("provisa_token", "fresh-token");
          setAuthVersion((v) => v + 1);
        }}
      >
        sign in
      </button>
      {children}
    </AuthProvider>
  );
}

describe("identity refresh after sign-in (REQ-1291)", () => {
  beforeEach(() => {
    mockFetchMe.mockReset();
    mockBootstrapStatus.mockReset();
    mockBootstrapStatus.mockResolvedValue(false);
    localStorage.clear();
  });

  it("refetches /auth/me when a sign-in bumps authVersion", async () => {
    mockFetchMe
      .mockRejectedValueOnce(new AuthMeError(401))
      .mockResolvedValueOnce(
        identity({ userId: "u1", assignments: [{ role_id: "platform_admin", domain_id: "*" }] }),
      );
    render(
      <SignInHarness>
        <CurrentIdentity />
      </SignInHarness>,
    );
    await waitFor(() => expect(screen.getByTestId("identity")).toHaveTextContent("anonymous"));
    expect(mockFetchMe).toHaveBeenCalledTimes(1);

    screen.getByTestId("sign-in").click();

    await waitFor(() => expect(screen.getByTestId("identity")).toHaveTextContent("u1"));
    expect(mockFetchMe).toHaveBeenCalledTimes(2);
  });

  it("does not delete the token a sign-in just stored, and lands in the app shell", async () => {
    const onSessionExpired = vi.fn();
    mockFetchMe
      .mockRejectedValueOnce(new AuthMeError(401))
      .mockResolvedValueOnce(
        identity({ userId: "u1", assignments: [{ role_id: "platform_admin", domain_id: "*" }] }),
      );
    render(
      <SignInHarness>
        <OnboardGate onSessionExpired={onSessionExpired}>
          <div data-testid="app-shell" />
        </OnboardGate>
      </SignInHarness>,
    );
    // Pre-login there is no token, so the gate has nothing to reject.
    await waitFor(() => expect(mockFetchMe).toHaveBeenCalledTimes(1));

    screen.getByTestId("sign-in").click();

    await waitFor(() => expect(screen.getByTestId("app-shell")).toBeInTheDocument());
    expect(localStorage.getItem("provisa_token")).toBe("fresh-token");
    expect(onSessionExpired).not.toHaveBeenCalled();
  });

  it("holds `loading` across the re-bootstrap so the gate never judges a stale identity", async () => {
    // The re-fetch is deliberately left pending: during it the token exists and userId is still
    // null. If loading were false there, OnboardGate would delete the token mid-flight.
    const onSessionExpired = vi.fn();
    let resolveSecond: (v: Awaited<ReturnType<typeof fetchMe>>) => void = () => {};
    mockFetchMe.mockRejectedValueOnce(new AuthMeError(401)).mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          resolveSecond = resolve;
        }),
    );
    render(
      <SignInHarness>
        <CurrentIdentity />
        <OnboardGate onSessionExpired={onSessionExpired}>
          <div data-testid="app-shell" />
        </OnboardGate>
      </SignInHarness>,
    );
    await waitFor(() => expect(mockFetchMe).toHaveBeenCalledTimes(1));

    screen.getByTestId("sign-in").click();

    await waitFor(() => expect(screen.getByTestId("identity")).toHaveTextContent("loading"));
    expect(localStorage.getItem("provisa_token")).toBe("fresh-token");
    expect(onSessionExpired).not.toHaveBeenCalled();

    resolveSecond(
      identity({ userId: "u1", assignments: [{ role_id: "platform_admin", domain_id: "*" }] }),
    );
    await waitFor(() => expect(screen.getByTestId("app-shell")).toBeInTheDocument());
  });
});

// REQ-1292: the reported scenario. The control plane was wiped, so the deployment has no
// administrator (`/auth/bootstrap-status` -> unclaimed), but the browser still holds a Firebase
// credential that verifies. "Token present" is therefore not proof the deployment has an
// administrator: the SPA skipped sign-in — the only place the first-login disclosure (REQ-1288)
// renders — and a hard refresh at /query landed on "create an organization". An unclaimed
// platform-admin slot outranks org onboarding.
describe("unclaimed platform-admin slot outranks org onboarding (REQ-1292)", () => {
  beforeEach(() => {
    mockFetchMe.mockReset();
    mockBootstrapStatus.mockReset();
    localStorage.setItem("provisa_token", "stale-but-valid");
  });

  it("sends a token-holding user back to sign-in instead of org onboarding", async () => {
    const onSessionExpired = vi.fn();
    resolvesTo({ userId: "u1" }); // valid credential, zero memberships — yesterday: "Get started"
    mockBootstrapStatus.mockResolvedValue(true);

    renderGate(onSessionExpired);

    await waitFor(() => expect(onSessionExpired).toHaveBeenCalled());
    expect(localStorage.getItem("provisa_token")).toBeNull();
    expect(screen.queryByTestId("onboard-org-page")).not.toBeInTheDocument();
    expect(screen.queryByTestId("app-shell")).not.toBeInTheDocument();
  });

  it("sends a token-holding platform admin back to sign-in too", async () => {
    // Assignments resolved from a stale identity do not administer THIS deployment: its admin slot
    // is still unclaimed. Falling through to the shell would hide that from the operator.
    const onSessionExpired = vi.fn();
    resolvesTo({ userId: "u1", assignments: [{ role_id: "platform_admin", domain_id: "*" }] });
    mockBootstrapStatus.mockResolvedValue(true);

    renderGate(onSessionExpired);

    await waitFor(() => expect(onSessionExpired).toHaveBeenCalled());
    expect(localStorage.getItem("provisa_token")).toBeNull();
    expect(screen.queryByTestId("app-shell")).not.toBeInTheDocument();
  });

  // 2026-11-17, cloud-dev: the slot was unclaimed and the browser's Firebase session still verified.
  // The gate dropped `provisa_token` but left the SDK signed in, so on the sign-in page every request
  // still carried a freshly minted bearer naming no org; the 401 it drew raised the non-dismissible
  // select-an-org prompt over the first-login page, and the provider button under it could not be
  // clicked -- the claim was never sent. Sending the user back to sign-in ends the whole session.
  it("ends the Firebase session too, so the sign-in page is reached signed out", async () => {
    const onSessionExpired = vi.fn();
    mockSignOutFirebase.mockClear();
    resolvesTo({ userId: "u1" });
    mockBootstrapStatus.mockResolvedValue(true);

    renderGate(onSessionExpired);

    await waitFor(() => expect(onSessionExpired).toHaveBeenCalled());
    expect(mockSignOutFirebase).toHaveBeenCalled();
    // Firebase is signed out before the sign-in page is asked for, or that page's first requests
    // still carry the old session.
    expect(mockSignOutFirebase.mock.invocationCallOrder[0]).toBeLessThan(
      onSessionExpired.mock.invocationCallOrder[0],
    );
  });

  it("clears a pending select-an-org prompt with the session it belonged to", async () => {
    const onSessionExpired = vi.fn();
    await noteOrgSelectionRefusal(
      new Response(JSON.stringify({ code: "auth.org_selection_required" }), { status: 401 }),
    );
    expect(orgSelectionRequired()).toBe(true);
    resolvesTo({ userId: "u1" });
    mockBootstrapStatus.mockResolvedValue(true);

    renderGate(onSessionExpired);

    await waitFor(() => expect(onSessionExpired).toHaveBeenCalled());
    expect(orgSelectionRequired()).toBe(false);
  });

  it("decides nothing while the slot answer is still in flight", async () => {
    const onSessionExpired = vi.fn();
    resolvesTo({ userId: "u1" });
    let resolveSlot: (unclaimed: boolean) => void = () => {};
    mockBootstrapStatus.mockImplementation(
      () =>
        new Promise((resolve) => {
          resolveSlot = resolve;
        }),
    );

    renderGate(onSessionExpired);

    await waitFor(() => expect(mockBootstrapStatus).toHaveBeenCalled());
    expect(screen.queryByTestId("onboard-org-page")).not.toBeInTheDocument();
    expect(screen.queryByTestId("app-shell")).not.toBeInTheDocument();
    expect(onSessionExpired).not.toHaveBeenCalled();
    expect(localStorage.getItem("provisa_token")).toBe("stale-but-valid");

    // Claimed after all -> today's behavior, unchanged.
    resolveSlot(false);
    expect(await screen.findByTestId("onboard-org-page")).toBeInTheDocument();
    expect(localStorage.getItem("provisa_token")).toBe("stale-but-valid");
    expect(onSessionExpired).not.toHaveBeenCalled();
  });

  it("surfaces a failed slot check instead of guessing which screen this is", async () => {
    resolvesTo({ userId: "u1" });
    mockBootstrapStatus.mockRejectedValue(new Error("bootstrap-status 503"));

    renderGate();

    expect(await screen.findByTestId("identity-unavailable")).toBeInTheDocument();
    expect(screen.queryByTestId("onboard-org-page")).not.toBeInTheDocument();
  });
});

// REQ-2006: a demo's visitor holds no account, so a deployment's unclaimed admin slot says nothing
// about them: clearing the session on it ended the visit and sent them to first-login. On a live
// sandbox that is every visitor of a deployment nobody has claimed.
describe("a live demo's visitor", () => {
  function visit() {
    startVisit();
    setStored("provisa_token", "provisa_pat_visitor", { global: true });
    setStored("provisa_org", "sbx0123456789ab", { global: true });
  }
  const member = {
    userId: "sandbox-visitor-sbx0123456789ab",
    orgMemberships: [{ org_id: "sbx0123456789ab", org_name: "Demo" }],
  };

  beforeEach(() => {
    mockFetchMe.mockReset();
    mockBootstrapStatus.mockReset();
    localStorage.clear();
    endVisit();
  });
  afterEach(() => endVisit());

  it("keeps its session and token on a deployment whose admin slot is unclaimed", async () => {
    const onSessionExpired = vi.fn();
    visit();
    resolvesTo(member);
    mockBootstrapStatus.mockResolvedValue(true);

    renderGate(onSessionExpired);

    await waitFor(() => expect(screen.getByTestId("app-shell")).toBeInTheDocument());
    expect(onSessionExpired).not.toHaveBeenCalled();
    expect(visitorActive()).toBe(true);
    expect(storedToken()).toBe("provisa_pat_visitor");
  });

  it("does not ask who holds the admin slot, and does not wait on the answer", async () => {
    visit();
    resolvesTo(member);
    mockBootstrapStatus.mockImplementation(() => new Promise(() => {}));

    renderGate();

    await waitFor(() => expect(screen.getByTestId("app-shell")).toBeInTheDocument());
    expect(mockBootstrapStatus).not.toHaveBeenCalled();
  });

  it("is told its sandbox is over when its token is refused, and is not sent to sign in", async () => {
    // A sandbox past its inactivity period: it is deleted, and its token with it.
    const onSessionExpired = vi.fn();
    localStorage.setItem("provisa_token", "login-token");
    visit();
    mockFetchMe.mockRejectedValue(new AuthMeError(401));
    fetchSandboxAddress.mockResolvedValue({ demo: "retail", ended: true });
    mockSignOutFirebase.mockClear();

    renderGate(onSessionExpired);

    expect(await screen.findByTestId("sandbox-over-open")).toBeInTheDocument();
    expect(fetchSandboxAddress).toHaveBeenCalledWith("sbx0123456789ab");
    expect(onSessionExpired).not.toHaveBeenCalled();
    expect(localStorage.getItem("provisa_token")).toBe("login-token");
    expect(mockSignOutFirebase).not.toHaveBeenCalled();
  });

  it("is told when what its sandbox was could not be asked, and may ask again", async () => {
    const onSessionExpired = vi.fn();
    visit();
    mockFetchMe.mockRejectedValue(new AuthMeError(401));
    fetchSandboxAddress.mockRejectedValueOnce(new Error("fetchSandboxAddress failed (503)"));
    fetchSandboxAddress.mockResolvedValue({ demo: "retail", ended: true });

    renderGate(onSessionExpired);

    (await screen.findByTestId("identity-unavailable-retry")).click();
    expect(await screen.findByTestId("sandbox-over-open")).toBeInTheDocument();
    expect(onSessionExpired).not.toHaveBeenCalled();
  });

  it("ends the visit when its token is refused and no sandbox was its, leaving the browser's login as it was", async () => {
    fetchSandboxAddress.mockResolvedValue({ demo: null, ended: false });
    const onSessionExpired = vi.fn();
    localStorage.setItem("provisa_token", "login-token");
    visit();
    mockFetchMe.mockRejectedValue(new AuthMeError(401));
    mockSignOutFirebase.mockClear();

    renderGate(onSessionExpired);

    await waitFor(() => expect(onSessionExpired).toHaveBeenCalled());
    expect(visitorActive()).toBe(false);
    expect(localStorage.getItem("provisa_token")).toBe("login-token");
    // The browser's own Firebase session is the login the visit never touched.
    expect(mockSignOutFirebase).not.toHaveBeenCalled();
  });

  it("still sends a signed-in user to first-login once the visit is over", async () => {
    const onSessionExpired = vi.fn();
    localStorage.setItem("provisa_token", "login-token");
    resolvesTo({ userId: "u1" });
    mockBootstrapStatus.mockResolvedValue(true);

    renderGate(onSessionExpired);

    await waitFor(() => expect(onSessionExpired).toHaveBeenCalled());
    expect(localStorage.getItem("provisa_token")).toBeNull();
  });
});

// Reported on cloud.provisa.dev 2026-12-13: an account refused by an org it is not a member of had
// its session ended, signed in again, and was refused again. The control plane's sign-in page says
// who is signed in and what they can do (components/InviteArrival), so the session is left alone.
describe("REQ-1289 on an org's own address", () => {
  const dom = (globalThis as unknown as { jsdom: { reconfigure(o: { url: string }): void } }).jsdom;
  const startUrl = window.location.href;

  beforeEach(() => {
    controlPlane.login.mockReset();
    mockSignOutFirebase.mockClear();
    declareBaseDomain("provisa.dev");
    dom.reconfigure({ url: "https://acme.provisa.dev/query" });
    localStorage.setItem("provisa_token", "t");
  });
  afterEach(() => {
    declareBaseDomain(null);
    dom.reconfigure({ url: startUrl });
    localStorage.clear();
  });

  it("sends a signed-in account that is not a member to the control plane, still signed in", async () => {
    const onSessionExpired = vi.fn();
    mockFetchMe.mockRejectedValue(new AuthMeError(403));
    renderGate(onSessionExpired);
    await waitFor(() => expect(controlPlane.login).toHaveBeenCalledTimes(1));
    expect(onSessionExpired).not.toHaveBeenCalled();
    expect(mockSignOutFirebase).not.toHaveBeenCalled();
    expect(localStorage.getItem("provisa_token")).toBe("t");
  });

  it("still ends a session the server does not accept (401)", async () => {
    const onSessionExpired = vi.fn();
    mockFetchMe.mockRejectedValue(new AuthMeError(401));
    renderGate(onSessionExpired);
    await waitFor(() => expect(onSessionExpired).toHaveBeenCalled());
    expect(controlPlane.login).not.toHaveBeenCalled();
  });
});
