// Copyright (c) 2026 Kenneth Stott
// Canary: 1e5c8a37-4d92-4f60-b7e1-9a2c3d0f6b48
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1066: an org's subscription tier is stored with the org and set by a platform administrator
// in Admin > Orgs; every tier-gated feature reads it.

import { beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "../../../test-utils/render";
import { expectFilterFindsEveryCell } from "../../../test-utils/listFilter";

vi.mock("../../../context/AuthContext", () => ({ useAuth: () => ({ multitenancy: true }) }));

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
    {
      id: "globex",
      name: "Globex",
      created_by: null,
      created_at: "",
      isolated_engine: false,
      tier: "premium",
    },
  ]),
  fetchInvites: vi.fn().mockResolvedValue([]),
  setOrgTier: vi.fn().mockResolvedValue(undefined),
  fetchOrgMembers: vi.fn().mockResolvedValue([]),
}));

import { setOrgTier } from "../../../api/admin";
import { OrgsTab } from "../OrgsTab";

beforeEach(() => localStorage.clear());

describe("an org's tier in Admin > Orgs", () => {
  it("lists the orgs matching every word of the search, or either side of or", async () => {
    render(<OrgsTab title="Admin — Orgs" />);
    await screen.findByTestId("org-tier-globex");
    fireEvent.change(screen.getByTestId("filter-input"), {
      target: { value: "acme or initech" },
    });
    expect(screen.getByTestId("org-tier-acme")).toBeInTheDocument();
    expect(screen.queryByTestId("org-tier-globex")).toBeNull();
  });

  it("finds each org by every text its row shows", async () => {
    render(<OrgsTab title="Admin — Orgs" />);
    await screen.findByTestId("org-tier-globex");
    await expectFilterFindsEveryCell(screen.getByTestId("filter-input"), () =>
      screen.getByTestId("orgs-list"),
    );
  });

  it("says nothing matches when the search empties the list", async () => {
    render(<OrgsTab title="Admin — Orgs" />);
    await screen.findByTestId("org-tier-globex");
    fireEvent.change(screen.getByTestId("filter-input"), { target: { value: "no-such-org" } });
    expect(screen.getByTestId("orgs-empty")).toHaveTextContent("No organizations match the filter");
  });

  it("shows each org's stored tier, and none as not set", async () => {
    render(<OrgsTab title="Admin — Orgs" />);
    await waitFor(() => expect(screen.getByTestId("org-tier-globex")).toHaveTextContent("Premium"));
    expect(screen.getByTestId("org-tier-acme")).toHaveTextContent("Not set");
  });

  it("stores the tier a platform administrator picks in the org's panel", async () => {
    render(<OrgsTab title="Admin — Orgs" />);
    fireEvent.click(await screen.findByTestId("org-row-acme"));
    fireEvent.click(await screen.findByTestId("org-edit-acme"));
    fireEvent.click(screen.getByTestId("org-tier"));
    fireEvent.click(await screen.findByRole("option", { name: "Standard", hidden: true }));
    fireEvent.click(screen.getByTestId("org-tier-save"));
    await waitFor(() => expect(setOrgTier).toHaveBeenCalledWith("acme", "standard"));
    await waitFor(() => expect(screen.getByTestId("org-tier-acme")).toHaveTextContent("Standard"));
  });
});
