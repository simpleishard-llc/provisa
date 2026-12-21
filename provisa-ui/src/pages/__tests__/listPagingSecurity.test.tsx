// Copyright (c) 2026 Kenneth Stott
// Canary: 8aa6d094-527f-40b8-8e61-9542d6ba9bd0
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2367: the Security pages hold 10,000 items and draw one page of rows. The Roles list pages
// its plain and derived roles as one list under one pager; the RLS rules page the same way.

import { describe, it, expect, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "../../test-utils/render";
import type { RLSRule } from "../../types/admin";

const COUNT = 10_000;
const pad = (i: number) => String(i).padStart(5, "0");

const ROLES = Array.from({ length: COUNT }, (_, i) => ({
  id: `role_${pad(i)}`,
  description: `role number ${i}`,
  capabilities: ["usage"],
  effectiveCapabilities: ["usage"],
  demonstrated: [],
  domain_access: ["sales"],
  effectiveDomains: ["sales"],
  parents: [],
  standard: false,
}));

const DERIVED = Array.from({ length: 20 }, (_, i) => ({
  attribute: `attr_${String(i).padStart(2, "0")}`,
  description: `derived ${i}`,
  values: ["eu", "us"],
  uses: [],
}));

const RULES: RLSRule[] = Array.from({ length: COUNT }, (_, i) => ({
  id: i + 1,
  tableId: null,
  domainId: "sales",
  actionName: null,
  tagId: null,
  roleId: `role_${pad(i)}`,
  filterExpr: `region = 'r${pad(i)}'`,
  description: `rule number ${i}`,
  rights: ["R"],
}));

vi.mock("../../context/AuthContext", () => ({
  useAuth: () => ({ capabilities: ["access_config"], rebind: vi.fn() }),
}));
vi.mock("../../hooks/useCapability", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../hooks/useCapability")>()),
  useCapability: () => true,
}));
// One Set for every render, as the provider's state is: a new one each render re-runs every
// effect that depends on it, and one whose answer re-renders the page then runs without end.
const checkedDomains = vi.hoisted(() => new Set<string>());
vi.mock("../../context/DomainFilterContext", () => ({
  useDomainFilter: () => ({
    setDomains: vi.fn(),
    setSelectedDomain: vi.fn(),
    selectedDomain: "all",
    checkedDomains,
  }),
}));
vi.mock("../../api/actions", () => ({
  fetchActions: async () => ({ functions: [], webhooks: [] }),
}));
vi.mock("../../hooks/useAdminQueries", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../hooks/useAdminQueries")>()),
  useRoles: () => ({ roles: ROLES, loading: false, refetch: vi.fn() }),
  useTables: () => ({ tables: [], loading: false, refetch: vi.fn() }),
  useDomains: () => ({ domains: [{ id: "sales" }], loading: false, refetch: vi.fn() }),
}));
vi.mock("../../hooks/useSecurityQueries", () => ({
  useRLSRules: () => ({ rlsRules: RULES, loading: false, refetch: vi.fn() }),
  useUpsertRole: () => ({ upsertRole: vi.fn(), loading: false }),
  useDeleteRole: () => ({ deleteRole: vi.fn(), loading: false }),
  useDeleteRoles: () => vi.fn(),
  useUpsertRlsRule: () => ({ upsertRlsRule: vi.fn(), loading: false }),
  useDeleteRlsRule: () => ({ deleteRlsRule: vi.fn(), loading: false }),
  useRevokeRoleGrants: () => ({ revokeFromTable: vi.fn(), revokeFromObject: vi.fn() }),
}));
vi.mock("../../api/admin", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../api/admin")>()),
  fetchDerivedRoles: vi.fn(async () => ({ roles: DERIVED, source: "deployment" })),
}));

import { SecurityPage } from "../SecurityPage";
import { SecurityRlsPage } from "../security/SecurityRlsPage";

const rows = () => document.querySelectorAll("tbody tr.list-row");

describe("REQ-2367 Roles list with 10,000 roles and derived roles", () => {
  it("draws at most one page of rows under one pager", async () => {
    render(<SecurityPage />);
    await waitFor(() => expect(screen.getByTestId("roles-pager")).toBeInTheDocument());
    expect(rows().length).toBe(50);
    expect(screen.getAllByTestId("roles-pager")).toHaveLength(1);
    expect(screen.queryByTestId("derived-roles-pager")).toBeNull();
  });

  it("pages the derived roles in the same list: its sort brings them to the first page", async () => {
    render(<SecurityPage />);
    await waitFor(() => expect(screen.getByTestId("roles-pager")).toBeInTheDocument());
    // The derived roles come after every plain role, so none is on the first page.
    await waitFor(() => expect(screen.queryByTestId("role-domains-role_00000")).not.toBeNull());
    expect(screen.queryByTestId("derived-role-row-attr_00")).toBeNull();
    fireEvent.click(screen.getByTestId("roles-sort-id"));
    await waitFor(() => expect(screen.getByTestId("derived-role-row-attr_00")).toBeInTheDocument());
    expect(rows().length).toBe(50);
    expect(screen.getAllByTestId("roles-pager")).toHaveLength(1);
  });

  it("its filter finds a role on a later page", async () => {
    render(<SecurityPage />);
    expect(screen.queryByTestId("role-domains-role_09999")).toBeNull();
    fireEvent.change(screen.getByTestId("filter-input"), { target: { value: "role_09999" } });
    expect(screen.getByTestId("role-domains-role_09999")).toBeInTheDocument();
  });
});

describe("REQ-2367 RLS rules with 10,000 rules", () => {
  it("draws at most one page of rows", () => {
    render(<SecurityRlsPage />);
    expect(rows().length).toBe(50);
    expect(screen.getByTestId("rules-pager")).toBeInTheDocument();
  });

  it("its filter finds a rule on a later page", () => {
    render(<SecurityRlsPage />);
    expect(screen.queryByTestId("rule-description-10000")).toBeNull();
    fireEvent.change(screen.getByTestId("filter-input"), { target: { value: "r09999" } });
    expect(screen.getByTestId("rule-description-10000")).toBeInTheDocument();
  });

  it("its sort orders across pages", () => {
    render(<SecurityRlsPage />);
    fireEvent.click(screen.getByTestId("rules-sort-id"));
    fireEvent.click(screen.getByTestId("rules-sort-id"));
    expect(screen.getByTestId("rule-description-10000")).toBeInTheDocument();
    expect(rows().length).toBe(50);
  });
});
