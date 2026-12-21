// Copyright (c) 2026 Kenneth Stott
// Canary: 2821789e-3e09-422a-ab64-43aa0556887b
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// The tour's Roles step as a demo sandbox's visitor: access_config opens the Roles page and
// user_management, which the sandbox never holds, defines roles (REQ-1327). The RBAC step waited on
// "+ Role", which the page draws only for user_management, so the visitor's tour sat on "Waiting for
// this page to finish loading" forever. And a read of the page that fails ends its loading, its
// error shown.

import { describe, it, expect, vi } from "vitest";
import { render, screen } from "../test-utils/render";
import { stepPageReady, tourStep } from "../test-utils/tourAnchor";
import { TOUR_STEPS, tourItinerary } from "../tour/tourSteps";

const reads = vi.hoisted(() => ({ rolesError: undefined as Error | undefined }));

vi.mock("../hooks/useCapability", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../hooks/useCapability")>()),
  // The sandbox role: everything a visitor is shown, never user_management (REQ-1597).
  useCapability: (c: string) => c !== "user_management",
}));
vi.mock("../context/AuthContext", () => ({ useAuth: () => ({ rebind: vi.fn() }) }));
// One Set for every render, as the provider's state is: a new one each render re-runs every
// effect that depends on it, and one whose answer re-renders the page then runs without end.
const checkedDomains = vi.hoisted(() => new Set<string>());
vi.mock("../context/DomainFilterContext", () => ({
  useDomainFilter: () => ({
    setDomains: vi.fn(),
    setSelectedDomain: vi.fn(),
    checkedDomains,
  }),
}));
vi.mock("../hooks/useAdminQueries", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../hooks/useAdminQueries")>()),
  useRoles: () => ({
    roles: reads.rolesError
      ? []
      : [
          {
            id: "sandbox",
            description: "What a visitor holds.",
            capabilities: [],
            effectiveCapabilities: [],
            demonstrated: [],
            domain_access: [],
            parents: [],
            standard: true,
          },
        ],
    loading: false,
    error: reads.rolesError,
    refetch: vi.fn(),
  }),
  useTables: () => ({ tables: [], loading: false, refetch: vi.fn() }),
  useDomains: () => ({ domains: [], loading: false, refetch: vi.fn() }),
}));
vi.mock("../hooks/useSecurityQueries", () => ({
  useRLSRules: () => ({ rlsRules: [], loading: false, refetch: vi.fn() }),
  useUpsertRole: () => ({ upsertRole: vi.fn(), loading: false }),
  useDeleteRole: () => ({ deleteRole: vi.fn(), loading: false }),
  useDeleteRoles: () => vi.fn(),
  useUpsertRlsRule: () => ({ upsertRlsRule: vi.fn(), loading: false }),
  useDeleteRlsRule: () => ({ deleteRlsRule: vi.fn(), loading: false }),
  useRevokeRoleGrants: () => ({ revokeFromTable: vi.fn(), revokeFromObject: vi.fn() }),
}));
vi.mock("../api/admin", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api/admin")>()),
  fetchDerivedRoles: vi.fn(async () => ({ roles: [], source: "deployment" })),
}));

import { SecurityPage } from "../pages/SecurityPage";
import { PAGE_READ_ERROR } from "../tour/waitForElement";

const keys = (kept: number[]) => kept.map((i) => TOUR_STEPS[i].key);

describe("the Roles steps for a reader without user_management", () => {
  it("keeps the RBAC step and drops the role-form step the page does not draw", () => {
    const kept = keys(tourItinerary((c) => c !== "user_management"));
    expect(kept).toContain("step18");
    expect(kept).not.toContain("stepRoleInherit");
    // A holder of user_management still has both.
    expect(keys(tourItinerary(() => true))).toEqual(
      expect.arrayContaining(["step18", "stepRoleInherit"]),
    );
  });

  it("finds the RBAC step's page ready: no '+ Role', the roles list drawn", async () => {
    reads.rolesError = undefined;
    render(<SecurityPage />, { initialEntries: [tourStep("step18").route!] });
    expect(await stepPageReady("step18")).toBeInTheDocument();
    expect(document.querySelector('[data-testid="toggle-role-form"]')).toBeNull();
    expect(document.querySelector('[data-testid="derived-roles-error"]')).toBeNull();
  });
});

describe("a read of the Roles page that fails", () => {
  it("ends the page's loading with the read's error shown, marked for the tour", async () => {
    reads.rolesError = new Error("fetch roles failed (403)");
    render(<SecurityPage />, { initialEntries: ["/security/roles"] });
    const shown = await screen.findByTestId("roles-read-error");
    expect(shown).toHaveTextContent("fetch roles failed (403)");
    expect(shown.matches(PAGE_READ_ERROR)).toBe(true);
    reads.rolesError = undefined;
  });
});
