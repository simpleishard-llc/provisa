// Copyright (c) 2026 Kenneth Stott
// Canary: 4d6970bf-f43c-4c42-9640-09ae98605711
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1235: under multi-tenancy the server refuses a request that names no org; it no longer
// picks the org of a user who belongs to exactly one. The request interceptors (lib/authFetch.ts,
// apolloClient.ts) read the org from localStorage `provisa_org`, so the org sign-in settles on
// has to be written there BEFORE the next request goes out — the roles query is that request.

import { describe, it, expect, vi, beforeEach } from "vitest";
import { act, fireEvent, render, screen, waitFor } from "../../test-utils/render";
import { AuthProvider, useAuth } from "../AuthContext";
import { currentActingRoles } from "../../lib/actingRole";
import { selectedEnv } from "../../lib/authFetch";

const fetchMe = vi.fn();
const refetchRoles = vi.fn();
const refetchDomains = vi.fn();

vi.mock("../../api/admin", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../api/admin")>()),
  fetchMe: (...args: unknown[]) => fetchMe(...args),
}));

vi.mock("../../hooks/useAdminQueries", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../hooks/useAdminQueries")>()),
  useRoles: () => ({ refetch: refetchRoles }),
  useDomains: () => ({ refetch: refetchDomains }),
}));

function Probe() {
  const { role, activeOrgId, loading, selectOrg, rebind } = useAuth();
  return (
    <div>
      <button onClick={() => void selectOrg("beta")}>select beta</button>
      <button onClick={() => void rebind()}>rebind</button>
      <span data-testid="loading">{String(loading)}</span>
      <span data-testid="role">{role?.id ?? "none"}</span>
      <span data-testid="org">{activeOrgId ?? "none"}</span>
    </div>
  );
}

const ROLES = {
  data: {
    roles: [
      { id: "org_admin", capabilities: ["user_management"], demonstrated: [], domainAccess: ["*"] },
    ],
  },
};

function identity(orgs: string[], activeOrgId: string | null) {
  return {
    dev_mode: false,
    user_id: "alice",
    assignments: [{ role_id: "org_admin", domain_id: "*" }],
    org_memberships: orgs.map((org_id) => ({ org_id, role: "org_admin" })),
    active_org_id: activeOrgId,
    env_capabilities: [],
  };
}

describe("the org a sign-in settles on is named on the requests that follow (REQ-1235)", () => {
  let orgWhenRolesWereFetched: string | null | undefined;

  beforeEach(() => {
    localStorage.clear();
    vi.clearAllMocks();
    orgWhenRolesWereFetched = undefined;
    refetchDomains.mockResolvedValue({ data: { domains: [] } });
    refetchRoles.mockImplementation(async () => {
      orgWhenRolesWereFetched = localStorage.getItem("provisa_org");
      return ROLES;
    });
  });

  function renderAuth() {
    return render(
      <AuthProvider authEnabled authSettled>
        <Probe />
      </AuthProvider>,
    );
  }

  it("stores a lone membership's org before the roles query is sent", async () => {
    // The server reports no active org: nothing named one on /auth/me.
    fetchMe.mockResolvedValue(identity(["kstott"], null));
    renderAuth();
    await waitFor(() => expect(screen.getByTestId("role")).toHaveTextContent("org_admin"));
    expect(orgWhenRolesWereFetched).toBe("kstott");
    expect(localStorage.getItem("provisa_org")).toBe("kstott");
    expect(screen.getByTestId("org")).toHaveTextContent("kstott");
  });

  it("stores the org the server reports as active", async () => {
    fetchMe.mockResolvedValue(identity(["acme", "beta"], "beta"));
    renderAuth();
    await waitFor(() => expect(screen.getByTestId("role")).toHaveTextContent("org_admin"));
    expect(orgWhenRolesWereFetched).toBe("beta");
  });

  it("keeps a stored org the user still belongs to", async () => {
    localStorage.setItem("provisa_org", "acme");
    fetchMe.mockResolvedValue(identity(["acme", "beta"], null));
    renderAuth();
    await waitFor(() => expect(screen.getByTestId("role")).toHaveTextContent("org_admin"));
    expect(orgWhenRolesWereFetched).toBe("acme");
  });

  it("names no org for a user in several orgs who has not chosen one", async () => {
    fetchMe.mockResolvedValue(identity(["acme", "beta"], null));
    renderAuth();
    await waitFor(() => expect(refetchRoles).toHaveBeenCalled());
    expect(orgWhenRolesWereFetched).toBeNull();
    expect(localStorage.getItem("provisa_org")).toBeNull();
  });

  // REQ-1935: the server refuses a role or an environment the named org does not give the caller, so
  // the read of the org selected carries neither from the one being left.
  it("reads the identity of an org selected, carrying nothing held in the one left", async () => {
    localStorage.setItem("provisa_org", "acme");
    localStorage.setItem("provisa_env", "acme-dev");
    const read: unknown[] = [];
    fetchMe.mockImplementation(async () => {
      read.push([localStorage.getItem("provisa_org"), currentActingRoles(), selectedEnv()]);
      return identity(["acme", "beta"], null);
    });
    renderAuth();
    await waitFor(() => expect(currentActingRoles()).toBe("org_admin"));

    fireEvent.click(screen.getByRole("button", { name: "select beta" }));
    expect(screen.getByTestId("loading")).toHaveTextContent("true");
    expect(screen.getByTestId("role")).toHaveTextContent("none");
    await waitFor(() => expect(screen.getByTestId("loading")).toHaveTextContent("false"));
    expect(read.at(-1)).toEqual(["beta", null, null]);
    expect(orgWhenRolesWereFetched).toBe("beta");
    expect(screen.getByTestId("org")).toHaveTextContent("beta");
    expect(screen.getByTestId("role")).toHaveTextContent("org_admin");
  });

  it("applies the org selected, not an older read that answers after it", async () => {
    localStorage.setItem("provisa_org", "acme");
    fetchMe.mockResolvedValue(identity(["acme", "beta"], null));
    renderAuth();
    await waitFor(() => expect(screen.getByTestId("loading")).toHaveTextContent("false"));

    let answerOlder: (me: unknown) => void = () => {};
    fetchMe.mockReturnValueOnce(
      new Promise((resolve) => {
        answerOlder = resolve;
      }),
    );
    fireEvent.click(screen.getByRole("button", { name: "rebind" }));
    fireEvent.click(screen.getByRole("button", { name: "select beta" }));
    await waitFor(() => expect(screen.getByTestId("loading")).toHaveTextContent("false"));
    expect(orgWhenRolesWereFetched).toBe("beta");

    const reads = refetchRoles.mock.calls.length;
    await act(async () => answerOlder({ ...identity(["acme"], "acme"), assignments: [] }));
    expect(refetchRoles).toHaveBeenCalledTimes(reads);
    expect(screen.getByTestId("role")).toHaveTextContent("org_admin");
    expect(screen.getByTestId("org")).toHaveTextContent("beta");
    expect(localStorage.getItem("provisa_org")).toBe("beta");
  });
});
