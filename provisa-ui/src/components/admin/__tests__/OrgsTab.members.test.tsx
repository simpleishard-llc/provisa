// Copyright (c) 2026 Kenneth Stott
// Canary: f7158730-073c-40ee-b489-a5400c24ffdb
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1305: with several organizations a person joins one by invitation, so an org's panel offers
// the invitation; a deployment of one organization adds a member by id.

import { beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "../../../test-utils/render";

const auth = vi.hoisted(() => ({ multitenancy: true }));
vi.mock("../../../context/AuthContext", () => ({ useAuth: () => auth }));

vi.mock("../../../api/admin", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../api/admin")>()),
  fetchOrgs: vi.fn().mockResolvedValue([
    {
      id: "acme",
      name: "Acme",
      created_by: null,
      created_at: "",
      isolated_engine: false,
      tier: null,
    },
  ]),
  fetchInvites: vi.fn().mockResolvedValue([]),
  fetchOrgMembers: vi.fn().mockResolvedValue([]),
  fetchOrgRoles: vi.fn().mockResolvedValue([{ id: "org_admin" }, { id: "analyst" }]),
  addOrgMember: vi.fn().mockResolvedValue(undefined),
}));

import { addOrgMember, fetchOrgRoles } from "../../../api/admin";
import { OrgsTab } from "../OrgsTab";

beforeEach(() => {
  localStorage.clear();
  vi.mocked(addOrgMember).mockClear();
});

async function openAcme() {
  render(<OrgsTab title="Admin — Orgs" />);
  fireEvent.click(await screen.findByTestId("org-row-acme"));
  await screen.findByTestId("org-members-acme");
}

describe("an org's members in Admin > Orgs", () => {
  it("offers the invitation, for that org, on a deployment of several organizations", async () => {
    auth.multitenancy = true;
    await openAcme();
    expect(screen.queryByTestId("org-member-user")).toBeNull();
    fireEvent.click(screen.getByTestId("org-member-invite"));
    expect(await screen.findByTestId("invite-create-form")).toBeInTheDocument();
    await waitFor(() => expect(fetchOrgRoles).toHaveBeenCalledWith("acme"));
    expect(screen.getByTestId("invite-org")).toHaveValue("Acme (acme)");
  });

  it("adds a member by id on a deployment of one organization", async () => {
    auth.multitenancy = false;
    await openAcme();
    expect(screen.queryByTestId("org-member-invite")).toBeNull();
    fireEvent.change(screen.getByTestId("org-member-user"), { target: { value: "jane" } });
    fireEvent.click(screen.getByTestId("org-member-add"));
    await waitFor(() => expect(addOrgMember).toHaveBeenCalledWith("acme", "jane"));
  });
});
