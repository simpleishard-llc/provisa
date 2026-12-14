// Copyright (c) 2026 Kenneth Stott
// Canary: 6ed8c1ba-c21c-4288-9077-b8a92fb96ae5
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2010: the retail demo's tour goes back to every role twice: in the header (retailEveryRole),
// and in the SQL explorer (retailAsAdmin), where its own picker may hold a set of roles a step
// handed it. Walked with the app's own identity, role picker and tour runner.

import { describe, it, expect, vi, beforeEach } from "vitest";
import { fireEvent, waitFor } from "@testing-library/react";
import { Route, Routes } from "react-router-dom";
import { render, screen } from "../test-utils/render";
import { AuthProvider, useAuth } from "../context/AuthContext";
import { NamedDemoContext } from "../context/NamedDemoContext";
import { RoleSelector } from "../components/RoleSelector";
import type { DemoTourStepDef } from "../tour/demoTour";

const fetchMe = vi.hoisted(() => vi.fn());
const refetchRoles = vi.hoisted(() => vi.fn());
vi.mock("../api/admin", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api/admin")>()),
  fetchMe: () => fetchMe(),
}));
vi.mock("../hooks/useAdminQueries", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../hooks/useAdminQueries")>()),
  useRoles: () => ({ refetch: refetchRoles }),
  useDomains: () => ({ refetch: () => Promise.resolve({ data: { domains: [] } }) }),
  useTourPrefetch: () => () => Promise.resolve(),
}));
vi.mock("../hooks/useOrgHas", () => {
  const read = () =>
    Promise.resolve({
      sources: new Set<string>(),
      tables: new Set<string>(),
      dataProducts: 0,
      pollyConfigured: true,
    });
  return { useOrgHas: () => read };
});
vi.mock("../pageChunks", () => ({ prefetchAllPageChunks: () => Promise.resolve() }));

const { TourProvider, useTour } = await import("../tour/useTour");

const ROLES = ["group_analyst", "reviewer", "sandbox"];

function Launcher() {
  const { startTour } = useTour();
  const { loading, actingRoles } = useAuth();
  return (
    <>
      <RoleSelector />
      <span data-testid="acting">{actingRoles ?? "none"}</span>
      {!loading && (
        <button type="button" onClick={() => startTour()}>
          launch
        </button>
      )}
    </>
  );
}

function walk(tour: DemoTourStepDef[]) {
  render(
    <NamedDemoContext.Provider
      value={{
        name: "retail",
        exampleQueries: [],
        tour,
        landing: null,
        notebook: [],
        orgFiles: [],
      }}
    >
      <AuthProvider authEnabled authSettled>
        <TourProvider>
          <Launcher />
          <Routes>
            <Route path="*" element={<p>page</p>} />
          </Routes>
        </TourProvider>
      </AuthProvider>
    </NamedDemoContext.Provider>,
    { initialEntries: ["/query"] },
  );
}

const next = async (title: string) => {
  await waitFor(
    () => expect(document.querySelector(".driver-popover-title")?.textContent).toBe(title),
    { timeout: 8000 },
  );
  fireEvent.click(document.querySelector(".driver-popover-next-btn")!);
};

describe("a tour step going back to every role", () => {
  beforeEach(() => {
    localStorage.clear();
    sessionStorage.clear();
    fetchMe.mockResolvedValue({
      dev_mode: false,
      user_id: "visitor",
      assignments: ROLES.map((role_id) => ({ role_id, domain_id: "*" })),
      org_memberships: [{ org_id: "demo", role: "sandbox" }],
      active_org_id: "demo",
      env_capabilities: [],
      derived_roles: [],
    });
    refetchRoles.mockResolvedValue({
      data: {
        roles: ROLES.map((id) => ({
          id,
          capabilities: ["query_development"],
          effectiveCapabilities: ["query_development"],
          demonstrated: [],
          domainAccess: ["*"],
        })),
      },
    });
  });

  it("sets the header's role back to All", async () => {
    walk([
      {
        key: "retailAsAnalyst",
        route: "/query",
        capability: "query_development",
        role: "group_analyst",
      },
      { key: "retailEveryRole", role: "all" },
      { key: "retailAsAnalyst", role: "group_analyst" },
    ]);
    fireEvent.click(await screen.findByText("launch"));
    await next("The data steward's rules, as a group analyst");
    await waitFor(() => expect(screen.getByTestId("acting")).toHaveTextContent(/^group_analyst$/));
    await next("Back to every role");
    await waitFor(() => expect(screen.getByTestId("acting")).toHaveTextContent(ROLES.join(",")), {
      timeout: 4000,
    });
  }, 30000);

  it("counts one Next however often a card already left is clicked", async () => {
    // The card left stays up until the next step's is: a second click on it opened the picker
    // again, or shut it before its option was picked.
    walk([
      {
        key: "retailAsAnalyst",
        route: "/query",
        capability: "query_development",
        role: "group_analyst",
      },
      { key: "retailEveryRole", role: "all" },
      { key: "retailAsAnalyst", role: "group_analyst" },
    ]);
    fireEvent.click(await screen.findByText("launch"));
    await waitFor(() => expect(document.querySelector(".driver-popover-next-btn")).not.toBeNull(), {
      timeout: 8000,
    });
    const button = document.querySelector(".driver-popover-next-btn")!;
    fireEvent.click(button);
    fireEvent.click(button);
    await waitFor(() => expect(screen.getByTestId("acting")).toHaveTextContent(/^group_analyst$/));
    await waitFor(
      () =>
        expect(document.querySelector(".driver-popover-title")?.textContent).toBe(
          "Back to every role",
        ),
      { timeout: 8000 },
    );
    expect(document.querySelector("[data-role-option]")).toBeNull();
  }, 30000);
});
