// Copyright (c) 2026 Kenneth Stott
// Canary: f6923701-0068-4263-9c10-68d2661b580a
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// The Roles and RLS pages show a row's detail in the right-hand panel, not under the row: one at
// a time, the row marked, another row swapping it; the "+" opener's form opens in the same panel
// under its own title; Escape never drops a form that is being typed into.

import { describe, it, expect, vi } from "vitest";
// REQ-2277 rule 6: names link to their panels for a viewer who opens them (EntityLink).
vi.mock("../../context/AuthContext", () => ({
  useAuth: () => ({
    capabilities: ["access_config", "org_settings", "source_registration", "table_registration"],
  }),
}));
import userEvent from "@testing-library/user-event";
import { render, screen, fireEvent, waitFor, within } from "../../test-utils/render";
import { openNewRole } from "../../test-utils/securityRoles";
import { expectFilterFindsEveryCell } from "../../test-utils/listFilter";

const upsertRoleSpy = vi.fn(async (_input: Record<string, unknown>) => ({
  success: true,
  message: "",
}));

const role = (id: string, detailsHidden = false) => ({
  id,
  description: `What ${id} is for.`,
  capabilities: id === "steward" ? ["data_residency", "manage_glossary"] : [],
  residencyValues: ["eu"],
  demonstrated: [],
  domain_access: ["sales"],
  parents: [],
  standard: false,
  detailsHidden,
});
const ROLES = [role("analyst"), role("steward"), role("locked", true)];
const RULES = [
  {
    id: 1,
    tableId: null,
    domainId: "sales",
    actionName: null,
    roleId: "analyst",
    filterExpr: "a",
    rights: ["R"],
    description: "A",
  },
  {
    id: 2,
    tableId: null,
    domainId: "sales",
    actionName: null,
    roleId: "steward",
    filterExpr: "region = 'emea'",
    rights: ["R", "U"],
    description: "Stewards read their region",
  },
];

vi.mock("../../hooks/useCapability", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../hooks/useCapability")>()),
  // REQ-1327: the roles page acts for a holder of the rights its actions ask.
  useCapability: () => true,
}));
// One Set for every render, as the provider's state is: a new one each render re-runs every
// effect that depends on it, and one whose answer re-renders the page then runs without end.
const checkedDomains = vi.hoisted(() => new Set<string>());
vi.mock("../../context/DomainFilterContext", () => ({
  useDomainFilter: () => ({
    domains: [],
    setDomains: vi.fn(),
    setSelectedDomain: vi.fn(),
    checkedDomains,
  }),
}));
vi.mock("../../hooks/useAdminQueries", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../hooks/useAdminQueries")>()),
  useRoles: () => ({ roles: ROLES, loading: false, refetch: vi.fn() }),
  useTables: () => ({ tables: [], loading: false, refetch: vi.fn() }),
  useDomains: () => ({ domains: [{ id: "sales" }], loading: false, refetch: vi.fn() }),
}));
vi.mock("../../hooks/useSecurityQueries", () => ({
  useRLSRules: () => ({ rlsRules: RULES, loading: false, refetch: vi.fn() }),
  useUpsertRole: () => ({ upsertRole: upsertRoleSpy, loading: false }),
  useDeleteRole: () => ({ deleteRole: vi.fn(), loading: false }),
  useDeleteRoles: () => vi.fn(),
  useUpsertRlsRule: () => ({ upsertRlsRule: vi.fn(), loading: false }),
  useDeleteRlsRule: () => ({ deleteRlsRule: vi.fn(), loading: false }),
  useRevokeRoleGrants: () => ({ revokeFromTable: vi.fn(), revokeFromObject: vi.fn() }),
}));
vi.mock("../../api/actions", () => ({
  fetchActions: vi.fn().mockResolvedValue({ functions: [], webhooks: [] }),
}));

vi.mock("../../api/admin", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../api/admin")>()),
  fetchDerivedRoles: vi.fn(async () => ({ roles: [], source: "deployment" })),
}));

import { SecurityRolesPage } from "../SecurityPage";
import { SecurityRlsPage } from "../security/SecurityRlsPage";

const rowIn = (list: string, text: string) =>
  within(screen.getByTestId(list)).getByText(text).closest("tr")!;

describe("the Security lists' search", () => {
  it("lists the roles matching every word of the search, or either side of or", () => {
    render(<SecurityRolesPage />);
    fireEvent.change(screen.getByTestId("filter-input"), {
      target: { value: "analyst or locked" },
    });
    const list = within(screen.getByTestId("roles-list"));
    expect(list.getByText("analyst")).toBeInTheDocument();
    expect(list.getByText("locked")).toBeInTheDocument();
    expect(list.queryByText("steward")).toBeNull();
  });

  it("lists the row rules matching every word of the search, or either side of or", () => {
    render(<SecurityRlsPage />);
    fireEvent.change(screen.getByTestId("filter-input"), {
      target: { value: "analyst or payroll" },
    });
    const list = within(screen.getByTestId("rules-list"));
    expect(list.getByText("analyst")).toBeInTheDocument();
    expect(list.queryByText("steward")).toBeNull();
  });

  it("finds each role by every text its row shows", async () => {
    render(<SecurityRolesPage />);
    await expectFilterFindsEveryCell(screen.getByTestId("filter-input"), () =>
      screen.getByTestId("roles-list"),
    );
  });

  it("finds each row rule by every text its row shows", async () => {
    render(<SecurityRlsPage />);
    await expectFilterFindsEveryCell(screen.getByTestId("filter-input"), () =>
      screen.getByTestId("rules-list"),
    );
  });

  it("says nothing matches when the search empties a list", () => {
    render(<SecurityRolesPage />);
    fireEvent.change(screen.getByTestId("filter-input"), { target: { value: "no-such-role" } });
    expect(screen.getByTestId("roles-empty")).toHaveTextContent("No roles match the filter.");
  });
});

describe("SecurityRolesPage: the right-hand detail panel", () => {
  it("shows the chosen role in the panel, marks its row, swaps and closes", () => {
    render(<SecurityRolesPage />);
    expect(screen.queryByTestId("roles-split-panel")).toBeNull();

    fireEvent.click(rowIn("roles-list", "analyst"));
    expect(screen.getByTestId("roles-split-title")).toHaveTextContent("analyst");
    expect(rowIn("roles-list", "analyst").className).toContain("row-selected");
    expect(within(screen.getByTestId("roles-split-panel")).getByTestId("edit-role-analyst")).toBe(
      screen.getByTestId("edit-role-analyst"),
    );

    fireEvent.click(rowIn("roles-list", "steward"));
    expect(screen.getByTestId("roles-split-title")).toHaveTextContent("steward");
    expect(rowIn("roles-list", "analyst").className).not.toContain("row-selected");

    fireEvent.click(screen.getByTestId("roles-split-close"));
    expect(screen.queryByTestId("roles-split-panel")).toBeNull();
  });

  it("opens no panel for a role whose details are hidden", () => {
    render(<SecurityRolesPage />);
    fireEvent.click(rowIn("roles-list", "locked"));
    expect(screen.queryByTestId("roles-split-panel")).toBeNull();
    expect(rowIn("roles-list", "locked").className).not.toContain("row-selected");
  });

  it("opens the new-role form in the panel, in place of the open role", async () => {
    render(<SecurityRolesPage />);
    fireEvent.click(rowIn("roles-list", "analyst"));
    await openNewRole();
    expect(screen.getByTestId("roles-split-title")).toHaveTextContent("New role");
    expect(
      within(screen.getByTestId("roles-split-panel")).getByTestId("role-id-input"),
    ).toBeTruthy();
    expect(rowIn("roles-list", "analyst").className).not.toContain("row-selected");
  });

  it("asks a new role only for what it needs to exist, then opens it in edit", async () => {
    upsertRoleSpy.mockClear();
    render(<SecurityRolesPage />);
    await openNewRole();
    const panel = within(screen.getByTestId("roles-split-panel"));
    // The short step: the id, and a domain of its own or a parent's. Nothing else.
    expect(panel.getByTestId("role-parent-select")).toBeTruthy();
    expect(panel.queryByText("Capabilities")).toBeNull();
    expect(panel.queryByTestId("role-req-per-sec")).toBeNull();

    // "steward" is in the list the mocked query answers, as a saved role would be.
    fireEvent.change(screen.getByTestId("role-id-input"), { target: { value: "steward" } });
    fireEvent.click(screen.getByRole("combobox", { name: "Domain Access" }));
    fireEvent.click(await screen.findByRole("option", { name: "sales", hidden: true }));
    fireEvent.click(screen.getByTestId("save-role"));

    await waitFor(() => expect(screen.getByTestId("save-role-steward")).toBeTruthy());
    expect(upsertRoleSpy).toHaveBeenCalledWith(
      expect.objectContaining({
        id: "steward",
        description: "What the role is for.",
        capabilities: [],
        domainAccess: ["sales"],
      }),
      true, // a new role is created
    );
    expect(screen.getByTestId("roles-split-title")).toHaveTextContent("steward");
    expect(rowIn("roles-list", "steward").className).toContain("row-selected");
    // Its detail is open in edit, with what the first step left out.
    expect(within(screen.getByTestId("roles-split-panel")).getByText("Capabilities")).toBeTruthy();
    expect(screen.getByTestId("role-req-per-sec")).toBeTruthy();
  });

  it("keeps Escape from dropping the form of a role being edited", () => {
    render(<SecurityRolesPage />);
    fireEvent.click(rowIn("roles-list", "analyst"));
    fireEvent.click(screen.getByTestId("edit-role-analyst"));
    fireEvent.keyDown(screen.getByTestId("roles-split-panel"), { key: "Escape" });
    expect(screen.getByTestId("save-role-analyst")).toBeTruthy();
  });
});

describe("SecurityRlsPage: the right-hand detail panel", () => {
  it("shows the chosen rule in the panel, marks its row, and swaps", () => {
    render(<SecurityRlsPage />);
    expect(screen.queryByTestId("rules-split-panel")).toBeNull();

    fireEvent.click(rowIn("rules-list", "analyst"));
    expect(screen.getByTestId("rules-split-title")).toHaveTextContent("RLS rule 1");
    expect(rowIn("rules-list", "analyst").className).toContain("row-selected");
    expect(within(screen.getByTestId("rules-split-panel")).getByTestId("edit-rule-1")).toBeTruthy();

    fireEvent.click(rowIn("rules-list", "steward"));
    expect(screen.getByTestId("rules-split-title")).toHaveTextContent("RLS rule 2");
  });

  it("opens the new-rule form in the panel, and Escape leaves it open", () => {
    render(<SecurityRlsPage />);
    fireEvent.click(screen.getByTestId("toggle-rule-form"));
    expect(screen.getByTestId("rules-split-title")).toHaveTextContent("New RLS rule");
    const panel = screen.getByTestId("rules-split-panel");
    expect(within(panel).getByTestId("save-rule")).toBeTruthy();
    fireEvent.keyDown(panel, { key: "Escape" });
    expect(screen.getByTestId("save-rule")).toBeTruthy();
  });
});

describe("the Security panels' head actions", () => {
  it("name a role's edit and delete in the shared hint", async () => {
    render(<SecurityRolesPage />);
    fireEvent.click(rowIn("roles-list", "analyst"));
    await userEvent.hover(screen.getByTestId("edit-role-analyst"));
    expect(await screen.findByRole("tooltip")).toHaveTextContent("Edit");
    await userEvent.unhover(screen.getByTestId("edit-role-analyst"));
    await userEvent.hover(screen.getByTestId("delete-role-analyst"));
    await waitFor(() => expect(screen.getByRole("tooltip")).toHaveTextContent("Delete"));
  });

  it("name a rule's edit and delete in the shared hint", async () => {
    render(<SecurityRlsPage />);
    fireEvent.click(rowIn("rules-list", "analyst"));
    await userEvent.hover(screen.getByTestId("edit-rule-1"));
    expect(await screen.findByRole("tooltip")).toHaveTextContent("Edit");
    await userEvent.unhover(screen.getByTestId("edit-rule-1"));
    await userEvent.hover(screen.getByTestId("delete-rule-1"));
    await waitFor(() => expect(screen.getByRole("tooltip")).toHaveTextContent("Delete"));
  });
});
