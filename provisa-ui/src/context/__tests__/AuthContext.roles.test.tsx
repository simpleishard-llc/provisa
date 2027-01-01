// Copyright (c) 2026 Kenneth Stott
// Canary: 6f0b31ad-27c4-4e9b-8a15-c3d9e6208b74
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1295: which role the client puts in X-Provisa-Role. The server honors that header only for
// roles the caller is assigned (tests/integration/test_org_creator_role_request.py), so a client
// that invents `admin` when its role list is empty turns one failed roles query into a session
// where every request 403s — the "Role 'admin' is not assigned to this user" screen a self-service
// org creator hit. Under enforced auth the role list must contain only assigned roles, or nothing.

import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, act, waitFor, fireEvent } from "../../test-utils/render";
import { AuthProvider, useAuth } from "../AuthContext";
import { SessionStorageError } from "../../lib/browserStorage";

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
  const { role, availableRoles, error, devMode, selectRole, refresh, capabilities, selectedRoles } =
    useAuth();
  return (
    <div>
      <button onClick={() => selectRole(availableRoles.find((r) => r.id === "analyst")!)}>
        act as analyst
      </button>
      <button onClick={() => selectRole("all")}>act as all</button>
      <button onClick={() => void refresh()}>refresh</button>
      <span data-testid="role">{role?.id ?? "none"}</span>
      <span data-testid="available">{availableRoles.map((r) => r.id).join(",") || "none"}</span>
      <span data-testid="error">{error ?? "none"}</span>
      <span data-testid="dev">{String(devMode)}</span>
      <span data-testid="caps">{capabilities.join(",") || "none"}</span>
      <span data-testid="acting">
        {selectedRoles
          .map((r) => r.id)
          .sort()
          .join(",") || "none"}
      </span>
    </div>
  );
}

function renderAuth(authEnabled: boolean) {
  return render(
    <AuthProvider authEnabled={authEnabled} authSettled>
      <Probe />
    </AuthProvider>,
  );
}

const ORG_ADMIN_IDENTITY = {
  dev_mode: false,
  user_id: "alice",
  assignments: [{ role_id: "org_admin", domain_id: "*" }],
  org_memberships: [{ org_id: "kstott", role: "org_admin" }],
  active_org_id: "kstott",
  env_capabilities: [],
};

const ORG_ROLE_CATALOG = {
  data: {
    roles: [
      { id: "admin", capabilities: ["admin"], demonstrated: [], domainAccess: ["*"] },
      { id: "analyst", capabilities: ["usage"], demonstrated: [], domainAccess: ["*"] },
      { id: "org_admin", capabilities: ["user_management"], demonstrated: [], domainAccess: ["*"] },
    ],
  },
};

// The roles as the server answers them: each with the rights it holds, inherited ones included.
const HELD_ROLES = [
  ["analyst", "usage"],
  ["org_admin", "user_management"],
  ["platform_admin", "cross_org"],
].map(([id, right]) => ({
  id,
  capabilities: [right],
  effectiveCapabilities: [right],
  demonstrated: [],
  domainAccess: ["*"],
}));

describe("AuthProvider role resolution (REQ-1295)", () => {
  beforeEach(() => {
    localStorage.clear();
    vi.clearAllMocks();
    refetchDomains.mockResolvedValue({ data: { domains: [] } });
  });

  it("offers only the roles the user is assigned, never the seeded `admin` row", async () => {
    fetchMe.mockResolvedValue(ORG_ADMIN_IDENTITY);
    refetchRoles.mockResolvedValue(ORG_ROLE_CATALOG);

    renderAuth(true);

    // `admin` and `analyst` exist in the org's role catalog; alice holds neither. Selecting one
    // would put it in X-Provisa-Role and 403 the request.
    // The element renders before its value resolves; wait for the value, not the node.
    await waitFor(() => expect(screen.getByTestId("available")).toHaveTextContent("org_admin"));
    expect(screen.getByTestId("available")).not.toHaveTextContent("analyst");
    expect(screen.getByTestId("role")).toHaveTextContent("org_admin");
    expect(screen.getByTestId("error")).toHaveTextContent("none");
  });

  it("acts as the union of every held role by default, and narrows to one chosen", async () => {
    // REQ-2155: a member holding several roles acts with their union unless they pick one.
    fetchMe.mockResolvedValue({
      ...ORG_ADMIN_IDENTITY,
      assignments: [
        { role_id: "org_admin", domain_id: "*" },
        { role_id: "analyst", domain_id: "*" },
      ],
    });
    refetchRoles.mockResolvedValue(ORG_ROLE_CATALOG);

    renderAuth(true);

    await waitFor(() =>
      expect(screen.getByTestId("acting")).toHaveTextContent("analyst,org_admin"),
    );
    fireEvent.click(screen.getByRole("button", { name: "act as analyst" }));
    await waitFor(() => expect(screen.getByTestId("acting")).toHaveTextContent(/^analyst$/));
  });

  it("reports a failed roles query instead of inventing an admin role", async () => {
    fetchMe.mockResolvedValue(ORG_ADMIN_IDENTITY);
    refetchRoles.mockRejectedValue(new Error("Org selection required"));

    renderAuth(true);

    // The element renders before its value resolves; wait for the value, not the node.
    await waitFor(() =>
      expect(screen.getByTestId("error")).toHaveTextContent(/Could not load roles/),
    );
    expect(screen.getByTestId("error")).toHaveTextContent(/Org selection required/);
    expect(screen.getByTestId("available")).toHaveTextContent("none");
    expect(screen.getByTestId("role")).toHaveTextContent("none");
  });

  it("adds what owning the environment being read confers to the caller's rights", async () => {
    // REQ-1528: the server derives the grant from who created the environment and reports it;
    // the UI offers what the server will accept, so the two read the same set.
    fetchMe.mockResolvedValue({
      ...ORG_ADMIN_IDENTITY,
      env_capabilities: ["relationship_registration"],
    });
    refetchRoles.mockResolvedValue(ORG_ROLE_CATALOG);

    renderAuth(true);

    await waitFor(() =>
      expect(screen.getByTestId("caps")).toHaveTextContent("relationship_registration"),
    );
  });

  it("adds what owning the environment confers only while acting as every held role", async () => {
    // REQ-1528 (amended 2026-11-14): one picked role shows exactly that role, as the server allows.
    fetchMe.mockResolvedValue({
      ...ORG_ADMIN_IDENTITY,
      assignments: [
        { role_id: "org_admin", domain_id: "*" },
        { role_id: "analyst", domain_id: "*" },
      ],
      env_capabilities: ["create_view"],
    });
    refetchRoles.mockResolvedValue({ data: { roles: HELD_ROLES } });

    renderAuth(true);

    await waitFor(() => expect(screen.getByTestId("caps")).toHaveTextContent("create_view"));
    fireEvent.click(screen.getByRole("button", { name: "act as analyst" }));
    await waitFor(() => expect(screen.getByTestId("caps")).toHaveTextContent(/^usage$/));
    fireEvent.click(screen.getByRole("button", { name: "act as all" }));
    await waitFor(() => expect(screen.getByTestId("caps")).toHaveTextContent("create_view"));
  });

  it("keeps the owner's rights for a member who picks the one data role they hold", async () => {
    // platform_admin is no data-plane role, so it is not one that has to be acted as.
    fetchMe.mockResolvedValue({
      ...ORG_ADMIN_IDENTITY,
      assignments: [
        { role_id: "platform_admin", domain_id: "*" },
        { role_id: "analyst", domain_id: "*" },
      ],
      env_capabilities: ["create_view"],
    });
    refetchRoles.mockResolvedValue({ data: { roles: HELD_ROLES } });

    renderAuth(true);

    await waitFor(() => expect(screen.getByTestId("caps")).toHaveTextContent("create_view"));
    fireEvent.click(screen.getByRole("button", { name: "act as analyst" }));
    await waitFor(() => expect(screen.getByTestId("acting")).toHaveTextContent(/^analyst$/));
    expect(screen.getByTestId("caps")).toHaveTextContent("create_view");
  });

  it("ignores a stored role the user is not assigned", async () => {
    // A prior session in this browser left `admin` behind — it must not be re-selected.
    localStorage.setItem("provisa_role", "admin");
    fetchMe.mockResolvedValue(ORG_ADMIN_IDENTITY);
    refetchRoles.mockResolvedValue(ORG_ROLE_CATALOG);

    renderAuth(true);

    // The element renders before its value resolves; wait for the value, not the node.
    await waitFor(() => expect(screen.getByTestId("role")).toHaveTextContent("org_admin"));
    // Cleared, not merely ignored: it is stamped into the `role=` parameter of /data/rest/docs,
    // whose Swagger page repeats it as X-Provisa-Role and gets a 403 for it.
    expect(localStorage.getItem("provisa_role")).toBeNull();
  });

  it("drops an acting role the caller no longer holds when the roles resolve again", async () => {
    // The org-switch case: selectedRole and `provisa_role` belong to the org being left. Keeping
    // them acting sends a role the user is not assigned in the org being entered, which the server
    // refuses 403 -- visible only on the OpenAPI page, the one surface that sends X-Provisa-Role.
    fetchMe.mockResolvedValue({
      ...ORG_ADMIN_IDENTITY,
      assignments: [
        { role_id: "org_admin", domain_id: "*" },
        { role_id: "analyst", domain_id: "*" },
      ],
    });
    refetchRoles.mockResolvedValue(ORG_ROLE_CATALOG);

    renderAuth(true);
    // The element renders before its value resolves; wait for the value, not the node.
    await waitFor(() => expect(screen.getByTestId("available")).toHaveTextContent("analyst"));
    await act(async () => {
      screen.getByRole("button", { name: "act as analyst" }).click();
    });
    expect(screen.getByTestId("role")).toHaveTextContent("analyst");

    fetchMe.mockResolvedValue(ORG_ADMIN_IDENTITY);
    await act(async () => {
      screen.getByRole("button", { name: "refresh" }).click();
    });

    // The element renders before its value resolves; wait for the value, not the node.
    await waitFor(() => expect(screen.getByTestId("role")).toHaveTextContent("org_admin"));
    expect(localStorage.getItem("provisa_role")).toBeNull();
  });

  it("lifts the loading gate when a refresh throws, and the caller hears why", async () => {
    // The role acted as is no longer held, so the refresh drops it, and the browser refuses: the
    // session's identity is never silently kept, so the refresh throws.
    const heard = vi.fn();
    function RefreshProbe() {
      const { loading, refresh } = useAuth();
      return (
        <>
          <button onClick={() => void refresh().catch(heard)}>refresh, hearing a failure</button>
          <span data-testid="loading">{String(loading)}</span>
        </>
      );
    }
    fetchMe.mockResolvedValue(ORG_ADMIN_IDENTITY);
    refetchRoles.mockResolvedValue(ORG_ROLE_CATALOG);
    render(
      <AuthProvider authEnabled authSettled>
        <RefreshProbe />
      </AuthProvider>,
    );
    await waitFor(() => expect(screen.getByTestId("loading")).toHaveTextContent("false"));

    localStorage.setItem("provisa_role", "analyst");
    const logged = vi.spyOn(console, "error").mockImplementation(() => {});
    const removeItem = vi.spyOn(Storage.prototype, "removeItem").mockImplementation(() => {
      throw new Error("blocked");
    });
    try {
      fireEvent.click(screen.getByRole("button", { name: "refresh, hearing a failure" }));
      await waitFor(() => expect(heard).toHaveBeenCalledWith(expect.any(SessionStorageError)));
      expect(screen.getByTestId("loading")).toHaveTextContent("false");
    } finally {
      removeItem.mockRestore();
      logged.mockRestore();
    }
  });

  it("acts as the data-plane role, not platform_admin, when both are assigned", async () => {
    // REQ-1297: the bootstrap super-admin holds platform_admin AND org_admin in the root org. The
    // role list came back in Postgres heap order with platform_admin first, so "All roles" sent
    // platform_admin in X-Provisa-Role and the data surfaces got a schema built for a role whose
    // capabilities are only the platform bypass — every demo table granted to analyst/org_admin
    // disappeared from the GraphQL schema.
    fetchMe.mockResolvedValue({
      ...ORG_ADMIN_IDENTITY,
      assignments: [
        { role_id: "platform_admin", domain_id: "*" },
        { role_id: "org_admin", domain_id: "*" },
      ],
    });
    refetchRoles.mockResolvedValue({
      data: {
        roles: [
          {
            id: "platform_admin",
            capabilities: ["platform_settings", "cross_org"],
            demonstrated: [],
            domainAccess: [],
          },
          {
            id: "org_admin",
            capabilities: ["user_management"],
            demonstrated: [],
            domainAccess: ["*"],
          },
        ],
      },
    });

    renderAuth(true);

    // The element renders before its value resolves; wait for the value, not the node.
    await waitFor(() => expect(screen.getByTestId("role")).toHaveTextContent("org_admin"));
    // Both stay selectable — only the default acting role changes.
    expect(screen.getByTestId("available")).toHaveTextContent("org_admin,platform_admin");
  });

  it("still grants the full-capability role where auth is not enforced", async () => {
    // No auth means the server grants every capability to every caller; the client mirrors that.
    fetchMe.mockRejectedValue(new Error("no identity"));
    refetchRoles.mockResolvedValue({ data: { roles: [] } });

    renderAuth(false);

    // The element renders before its value resolves; wait for the value, not the node.
    await waitFor(() => expect(screen.getByTestId("dev")).toHaveTextContent("true"));
    expect(screen.getByTestId("role")).toHaveTextContent("admin");
    expect(screen.getByTestId("error")).toHaveTextContent("none");
  });
});
