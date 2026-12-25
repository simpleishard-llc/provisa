// Copyright (c) 2026 Kenneth Stott
// Canary: 1a36868d-bd63-4286-8deb-1015f8c50e7d
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2060 (amended 2026-12-09): a held platform_admin acts only when the request names it; a
// request naming no role acts as the default role alone. So every platform-plane call the admin UI
// makes (orgs, invites) must name platform_admin when the user acts as platform admin -- including
// the FIRST call a page makes in the render that switched to it, which runs its effect before the
// auth provider's own effects do.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { useEffect } from "react";
import { render, screen, waitFor, fireEvent } from "../../test-utils/render";
import { AuthProvider, useAuth } from "../AuthContext";
import { CapabilityGate } from "../../components/CapabilityGate";
import { installAuthFetch } from "../../lib/authFetch";
import { ROLE_HEADER, setActingRoles } from "../../lib/actingRole";

const fetchMe = vi.fn();
const refetchRoles = vi.fn();
const refetchDomains = vi.fn();

vi.mock("../../lib/firebase", () => ({ currentFirebaseToken: vi.fn(async () => null) }));
vi.mock("../../lib/sessionToken", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../lib/sessionToken")>()),
  storedToken: vi.fn(() => "token-1"),
}));

vi.mock("../../api/admin", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../api/admin")>()),
  fetchMe: (...args: unknown[]) => fetchMe(...args),
}));

vi.mock("../../hooks/useAdminQueries", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../hooks/useAdminQueries")>()),
  useRoles: () => ({ refetch: refetchRoles }),
  useDomains: () => ({ refetch: refetchDomains }),
}));

const PLATFORM_AND_ORG_ADMIN = {
  dev_mode: false,
  billing: false,
  control_plane_id: "cp",
  user_id: "root",
  assignments: [
    { role_id: "org_admin", domain_id: "*" },
    { role_id: "platform_admin", domain_id: "*" },
  ],
  derived_roles: [],
  org_memberships: [{ org_id: "default", role: "org_admin" }],
  active_org_id: "default",
  env_capabilities: [],
};

const role = (id: string, caps: string[]) => ({
  id,
  description: id,
  standard: true,
  capabilities: caps,
  effectiveCapabilities: caps,
  demonstrated: [],
  domainAccess: ["*"],
});

const ROLES = {
  data: {
    roles: [
      role("org_admin", ["user_management", "org_settings"]),
      role("platform_admin", ["cross_org", "platform_settings"]),
    ],
  },
};

// The headers each platform-plane call went out with, by path.
let sent: { path: string; role: string | null }[] = [];
const original = window.fetch;

// The Orgs page's calls, made from an effect the moment the page mounts (OrgsTab does the same).
function OrgsPage() {
  useEffect(() => {
    void window.fetch("/admin/orgs");
    void window.fetch("/admin/invites");
  }, []);
  return <span data-testid="orgs-page">orgs</span>;
}

function Picker() {
  const { availableRoles, selectRole } = useAuth();
  return (
    <>
      <button onClick={() => selectRole("all")}>all roles</button>
      {availableRoles.map((r) => (
        <button key={r.id} onClick={() => selectRole(r)}>
          {`act as ${r.id}`}
        </button>
      ))}
    </>
  );
}

function renderAdmin() {
  return render(
    <AuthProvider authEnabled authSettled>
      <Picker />
      <CapabilityGate capability="cross_org" fallback={<span>not authorized</span>}>
        <OrgsPage />
      </CapabilityGate>
    </AuthProvider>,
  );
}

function platformCalls() {
  return sent.filter((s) => s.path === "/admin/orgs" || s.path === "/admin/invites");
}

describe("platform-plane calls name platform_admin (REQ-2060)", () => {
  beforeEach(() => {
    localStorage.clear();
    vi.clearAllMocks();
    sent = [];
    setActingRoles(null);
    fetchMe.mockResolvedValue(PLATFORM_AND_ORG_ADMIN);
    refetchRoles.mockResolvedValue(ROLES);
    refetchDomains.mockResolvedValue({ data: { domains: [] } });
    window.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input instanceof URL ? input.href : input.url;
      sent.push({ path: url, role: new Headers(init?.headers).get(ROLE_HEADER) });
      return new Response("[]", { status: 200 });
    }) as typeof window.fetch;
    installAuthFetch();
  });

  afterEach(() => {
    window.fetch = original;
    setActingRoles(null);
  });

  it("names platform_admin on the first calls after switching to it from the refusal", async () => {
    localStorage.setItem("provisa_role", "org_admin");
    renderAdmin();
    // Acting as org_admin, the Orgs page is refused and platform_admin is offered.
    const offer = await screen.findByTestId("role-switch-platform_admin");
    expect(platformCalls()).toEqual([]);
    fireEvent.click(offer);
    await screen.findByTestId("orgs-page");
    await waitFor(() => expect(platformCalls()).toHaveLength(2));
    for (const call of platformCalls()) expect(call.role).toBe("platform_admin");
  });

  it("names platform_admin on the first calls when the picker switches to it", async () => {
    localStorage.setItem("provisa_role", "org_admin");
    renderAdmin();
    fireEvent.click(await screen.findByText("act as platform_admin"));
    await screen.findByTestId("orgs-page");
    await waitFor(() => expect(platformCalls()).toHaveLength(2));
    for (const call of platformCalls()) expect(call.role).toBe("platform_admin");
  });

  it("names platform_admin on a page opened with platform_admin already the acting role", async () => {
    localStorage.setItem("provisa_role", "platform_admin");
    renderAdmin();
    await screen.findByTestId("orgs-page");
    await waitFor(() => expect(platformCalls()).toHaveLength(2));
    for (const call of platformCalls()) expect(call.role).toBe("platform_admin");
  });

  it("names platform_admin among the set under All roles", async () => {
    renderAdmin();
    await screen.findByTestId("orgs-page");
    await waitFor(() => expect(platformCalls()).toHaveLength(2));
    for (const call of platformCalls())
      expect(call.role?.split(",").sort()).toEqual(["org_admin", "platform_admin"]);
  });
});
