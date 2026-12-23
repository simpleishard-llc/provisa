// Copyright (c) 2026 Kenneth Stott
// Canary: 7d07e241-1d48-41e4-b88f-740057ed77cd
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// Admin > Domains: the trash icon asks before it deletes. A click opens the shared confirmation
// naming the domain; nothing is deleted until it is confirmed, and Cancel deletes nothing.

import { describe, it, expect, vi, beforeEach } from "vitest";
import { screen, fireEvent, waitFor, within } from "@testing-library/react";
import { render } from "../../test-utils/render";

const deleteDomain = vi.fn(async (_id: string) => ({ success: true, message: "ok" }));
const refetch = vi.fn(async () => undefined);
// One object per hook, the same on every render: the page derives state from these in effects.
const hooks = vi.hoisted(() => ({
  sources: { loading: false, sources: [] },
  domains: {
    loading: false,
    domains: [
      {
        id: "sales",
        description: "Sales",
        alias: null,
        stewards: [],
        stewardField: { people: [], roles: [] },
        effectiveStewards: [],
      },
    ],
    refetch: undefined as unknown,
  },
  tables: { loading: false, tables: [] },
  relationships: { loading: false, relationships: [] },
  rls: { loading: false, rlsRules: [] },
  roles: { roles: [] },
}));

vi.mock("../../hooks/useAdminQueries", async (orig) => ({
  ...(await orig<typeof import("../../hooks/useAdminQueries")>()),
  useSources: () => hooks.sources,
  useDomains: () => ({ ...hooks.domains, domains: hooks.domains.domains, refetch }),
  useTables: () => hooks.tables,
  useRelationships: () => hooks.relationships,
  useRLSRules: () => hooks.rls,
  useRoles: () => hooks.roles,
  useCreateDomain: () => ({ createDomain: vi.fn() }),
  useDeleteDomain: () => ({ deleteDomain }),
}));

vi.mock("../../context/AuthContext", () => ({
  useAuth: () => ({
    role: { id: "org_admin", capabilities: ["org_settings", "domain_admin"], domain_access: ["*"] },
    capabilities: ["org_settings", "domain_admin"],
    selectedRoles: ["org_admin"],
    user: { id: "u", username: "u" },
  }),
}));

vi.mock("../../api/admin", async (orig) => ({
  ...(await orig<typeof import("../../api/admin")>()),
  fetchSettings: vi.fn(async () => ({
    naming: { use_domains: true },
    names: { clash_policy: "refuse" },
    columns: { default_read_roles: ["viewer"] },
    // REQ-1327: the org's sample size and remote row limit, which the Domains tab edits.
    sampling: { default_sample_size: 100 },
    graphql_remote: { max_rows: 1000 },
    federation: { enabled: false, subgraph_name: "provisa", sdl_role: null },
  })),
}));

import { AdminPage } from "../AdminPage";

describe("Admin > Domains: deleting a domain", () => {
  beforeEach(() => {
    localStorage.clear();
    deleteDomain.mockClear();
    refetch.mockClear();
  });

  async function openConfirmation() {
    render(<AdminPage />, { initialEntries: ["/admin/domains"] });
    // REQ-2277: the domain's panel holds its delete; the row opens it.
    fireEvent.click(await screen.findByTestId("domain-row-sales"));
    fireEvent.click(await screen.findByRole("button", { name: "Delete domain sales" }));
    return screen.findByRole("dialog");
  }

  it("asks first, naming the domain, and deletes nothing on the click", async () => {
    const dialog = await openConfirmation();
    expect(within(dialog).getByText('Delete domain "sales"?')).toBeInTheDocument();
    expect(
      within(dialog).getByText(
        "The domain is removed. A domain that is still in use cannot be deleted.",
      ),
    ).toBeInTheDocument();
    expect(deleteDomain).not.toHaveBeenCalled();
  });

  it("deletes on confirm", async () => {
    const dialog = await openConfirmation();
    fireEvent.click(within(dialog).getByRole("button", { name: "Delete" }));
    await waitFor(() => expect(deleteDomain).toHaveBeenCalledWith("sales"));
    await waitFor(() => expect(refetch).toHaveBeenCalled());
  });

  it("deletes nothing on cancel", async () => {
    const dialog = await openConfirmation();
    fireEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(deleteDomain).not.toHaveBeenCalled();
  });
});
