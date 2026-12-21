// Copyright (c) 2026 Kenneth Stott
// Canary: 6e1a9d4c-3b7f-4c2e-9a8d-5f0b2c7e1d94
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1679: an RLS rule may target a tracked function or webhook. The form offers "Action" as a
// scope, lists the registered actions, stages actionName through upsertRlsRule, and the rules
// table shows an action-scoped rule as such.

import { describe, it, expect, vi } from "vitest";
// REQ-2277 rule 6: names link to their panels for a viewer who opens them (EntityLink).
vi.mock("../../context/AuthContext", () => ({
  useAuth: () => ({
    capabilities: ["access_config", "org_settings", "source_registration", "table_registration"],
  }),
}));
import userEvent from "@testing-library/user-event";
import { render, screen, fireEvent, waitFor, within } from "../../test-utils/render";

const upsertRlsRuleSpy = vi.fn(async (_input: Record<string, unknown>) => ({
  success: true,
  message: "",
}));
const deleteRlsRuleSpy = vi.fn(async () => ({ success: true, message: "" }));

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
    setDomains: vi.fn(),
    setSelectedDomain: vi.fn(),
    selectedDomain: "all",
    checkedDomains,
  }),
}));

vi.mock("../../api/actions", () => ({
  fetchActions: async () => ({
    functions: [{ name: "customer_lookup", domainId: "sales" }],
    webhooks: [{ name: "notify_ops", domainId: "ops" }],
  }),
}));

vi.mock("../../hooks/useAdminQueries", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../hooks/useAdminQueries")>()),
  useRoles: () => ({
    roles: [
      {
        id: "analyst",
        description: "What analyst is for.",
        capabilities: [],
        demonstrated: [],
        domain_access: ["*"],
      },
    ],
    loading: false,
    refetch: vi.fn(),
  }),
  useTables: () => ({ tables: [], loading: false, refetch: vi.fn() }),
  useDomains: () => ({ domains: [], loading: false, refetch: vi.fn() }),
}));

vi.mock("../../hooks/useSecurityQueries", () => ({
  useRLSRules: () => ({
    rlsRules: [
      {
        id: 9,
        tableId: null,
        domainId: null,
        actionName: "customer_lookup",
        roleId: "analyst",
        filterExpr: "region = 'east'",
        rights: ["R"],
      },
    ],
    loading: false,
    refetch: vi.fn(),
  }),
  useUpsertRole: () => ({ upsertRole: vi.fn(), loading: false }),
  useDeleteRole: () => ({ deleteRole: vi.fn(), loading: false }),
  useUpsertRlsRule: () => ({ upsertRlsRule: upsertRlsRuleSpy, loading: false }),
  useDeleteRlsRule: () => ({ deleteRlsRule: deleteRlsRuleSpy, loading: false }),
  useRevokeRoleGrants: () => ({ revokeFromTable: vi.fn(), revokeFromObject: vi.fn() }),
}));

import { SecurityRlsPage } from "../security/SecurityRlsPage";

// Mantine Select portals its listbox; jsdom applies no layout so it reads as hidden.
async function selectOption(combobox: HTMLElement, name: string | RegExp) {
  await userEvent.click(combobox);
  const listboxId = combobox.getAttribute("aria-controls");
  const listbox = listboxId ? document.getElementById(listboxId) : null;
  if (!listbox) throw new Error(`No listbox for combobox ${combobox.getAttribute("data-testid")}`);
  const option = await within(listbox).findByRole("option", { name, hidden: true });
  await userEvent.click(option);
}

describe("SecurityPage — RLS rules on actions (REQ-1679)", () => {
  it("lists an action-scoped rule with its action", () => {
    render(<SecurityRlsPage />);
    expect(screen.getByTestId("rule-scope-9")).toHaveTextContent("customer_lookup");
  });

  it("shows no origin on a rule (REQ-1919)", () => {
    // A configuration seeds the store once; nothing marks a rule as having come from one.
    render(<SecurityRlsPage />);
    expect(screen.queryByTestId("origin-badge")).toBeNull();
    expect(screen.queryByText("declared in config")).toBeNull();
  });

  it("stages actionName when the scope is an action", async () => {
    upsertRlsRuleSpy.mockClear();
    render(<SecurityRlsPage />);
    fireEvent.click(screen.getByTestId("toggle-rule-form"));
    await selectOption(screen.getByTestId("rule-apply-to"), /Action/);
    await selectOption(screen.getByTestId("rule-action-select"), "notify_ops");
    await selectOption(screen.getByTestId("rule-role-select"), "analyst");
    fireEvent.change(screen.getByLabelText("Filter Expression"), {
      target: { value: "1 = 1" },
    });
    fireEvent.change(screen.getByTestId("rule-description"), {
      target: { value: "Every row, for the test." },
    });
    fireEvent.click(screen.getByTestId("save-rule"));
    await waitFor(() => expect(upsertRlsRuleSpy).toHaveBeenCalled());
    expect(upsertRlsRuleSpy.mock.calls[0][0]).toMatchObject({
      actionName: "notify_ops",
      tableId: null,
      domainId: null,
      roleId: "analyst",
      filterExpr: "1 = 1",
    });
  });

  it("names in the footer what a rule still lacks, and saves nothing", async () => {
    upsertRlsRuleSpy.mockClear();
    render(<SecurityRlsPage />);
    fireEvent.click(screen.getByTestId("toggle-rule-form"));
    fireEvent.click(screen.getByTestId("save-rule"));
    expect(await screen.findByTestId("form-problem")).toHaveTextContent(
      "Before saving, choose or fill in: Table, Role, Filter Expression, Description",
    );
    await selectOption(screen.getByTestId("rule-apply-to"), /Action/);
    await selectOption(screen.getByTestId("rule-role-select"), "analyst");
    fireEvent.click(screen.getByTestId("save-rule"));
    expect(screen.getByTestId("form-problem")).toHaveTextContent(
      "Before saving, choose or fill in: Action, Filter Expression, Description",
    );
    expect(upsertRlsRuleSpy).not.toHaveBeenCalled();
  });

  it("asks before it deletes a rule, and deletes only on confirm", async () => {
    deleteRlsRuleSpy.mockClear();
    render(<SecurityRlsPage />);
    // The delete action is in the rule's expanded row.
    fireEvent.click(screen.getByTestId("rule-scope-9"));
    fireEvent.click(await screen.findByTestId("delete-rule-9"));
    const dialog = await screen.findByRole("dialog");
    expect(dialog.textContent).toContain("Delete this RLS rule?");
    expect(dialog.textContent).toContain('Role "analyst" is no longer limited by this rule.');
    expect(deleteRlsRuleSpy).not.toHaveBeenCalled();

    fireEvent.click(within(dialog).getByRole("button", { name: "Delete" }));
    await waitFor(() =>
      expect(deleteRlsRuleSpy).toHaveBeenCalledWith(
        "analyst",
        null,
        null,
        "customer_lookup",
        null,
        9,
      ),
    );
  });
});
