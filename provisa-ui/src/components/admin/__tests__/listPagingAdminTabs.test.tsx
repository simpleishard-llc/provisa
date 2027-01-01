// Copyright (c) 2026 Kenneth Stott
// Canary: f6a8ff6c-2887-4d78-a1c3-6b8e6e318410
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2367: the admin tabs hold 10,000 items and draw one page of rows; their filter and sort run
// over all of them. Roles, Domains, Orgs and Invite links.

import { describe, it, expect, vi } from "vitest";
import { fireEvent, render, screen } from "../../../test-utils/render";
import type { Domain } from "../../../types/admin";
import type { OrgInvite } from "../../../api/admin";

const COUNT = 10_000;
const pad = (i: number) => String(i).padStart(5, "0");

const ORG_ROLES = Array.from({ length: COUNT }, (_, i) => ({
  id: `role_${pad(i)}`,
  description: `role number ${i}`,
  standard: false,
  capabilities: ["usage"],
  effectiveCapabilities: ["usage"],
  domain_access: ["sales"],
}));

const DOMAINS: Domain[] = Array.from({ length: COUNT }, (_, i) => ({
  id: `dom_${pad(i)}`,
  description: `domain number ${i}`,
  graphqlAlias: null,
  stewards: [],
  stewardField: { people: [], roles: [] },
  parentDomainId: null,
  effectiveStewards: [],
  isSystem: false,
}));

const ORGS = Array.from({ length: COUNT }, (_, i) => ({
  id: `org_${pad(i)}`,
  name: `Org ${i}`,
  created_by: null,
  created_at: "",
  isolated_engine: false,
  tier: null,
}));

const INVITES: OrgInvite[] = Array.from({ length: COUNT }, (_, i) => ({
  token: `tok_${pad(i)}`,
  org_id: "org_00000",
  org_name: "Org 0",
  role_id: null,
  email: null,
  created_by: "ada",
  expires_at: "2099-01-01T00:00:00Z",
  used_at: null,
  used_by: null,
  uses: 0,
  max_uses: 1,
  env_policy: "none",
  env_ttl_seconds: null,
  env_name: null,
}));

vi.mock("../../../context/AuthContext", () => ({ useAuth: () => ({ multitenancy: true }) }));

vi.mock("../../../api/admin", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../api/admin")>()),
  fetchOrgRoles: vi.fn(async () => ORG_ROLES),
  fetchOrgs: vi.fn(async () => ORGS),
  fetchInvites: vi.fn(async () => INVITES),
  fetchOrgMembers: vi.fn(async () => []),
}));
vi.mock("../../../hooks/useAdminQueries", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../hooks/useAdminQueries")>()),
  useDomains: () => ({ domains: DOMAINS, loading: false, refetch: vi.fn() }),
  useRoles: () => ({ roles: [], loading: false, refetch: vi.fn() }),
  useCreateDomain: () => ({ createDomain: vi.fn() }),
  useDeleteDomain: () => ({ deleteDomain: vi.fn() }),
  useDeleteDomains: () => vi.fn(),
}));
vi.mock("../../../hooks/useTagQueries", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../hooks/useTagQueries")>()),
  useTagAssignments: () => ({ tagAssignments: [], loading: false }),
}));
vi.mock("../settingsCards", () => ({
  ApolloSubgraphCard: () => null,
  DomainModeCard: () => null,
  NameClashPolicyCard: () => null,
  NamingConventionsCard: () => null,
  OrgProcessingCards: () => null,
}));
vi.mock("../DefaultReadRolesCard", () => ({ DefaultReadRolesCard: () => null }));

import { RolesTab } from "../RolesTab";
import { DomainsTab } from "../DomainsTab";
import { OrgsTab } from "../OrgsTab";

const rowsOf = (list: string) => screen.getByTestId(list).querySelectorAll("tbody tr.list-row");

describe("REQ-2367 Roles tab with 10,000 roles", () => {
  it("draws at most one page of rows, and its sort orders across pages", async () => {
    render(<RolesTab orgId="acme" />);
    await screen.findByTestId("org-roles-pager");
    expect(rowsOf("org-roles-list").length).toBe(50);
    expect(screen.queryByTestId("role-description-role_09999")).toBeNull();
    fireEvent.click(screen.getByTestId("org-roles-sort-id"));
    fireEvent.click(screen.getByTestId("org-roles-sort-id"));
    expect(screen.getByTestId("role-description-role_09999")).toBeInTheDocument();
    expect(rowsOf("org-roles-list").length).toBe(50);
  });
});

describe("REQ-2367 Domains tab with 10,000 domains", () => {
  it("draws at most one page of rows", async () => {
    render(<DomainsTab title="Domains" domainsEnabled onDomainModeChanged={() => {}} />);
    await screen.findByTestId("domains-pager");
    expect(rowsOf("domains-list").length).toBe(50);
  });

  it("its filter finds a domain on a later page", async () => {
    render(<DomainsTab title="Domains" domainsEnabled onDomainModeChanged={() => {}} />);
    await screen.findByTestId("domains-pager");
    expect(screen.queryByTestId("domain-row-dom_09999")).toBeNull();
    fireEvent.change(screen.getByTestId("domains-filter"), { target: { value: "dom_09999" } });
    expect(screen.getByTestId("domain-row-dom_09999")).toBeInTheDocument();
  });

  it("its sort orders across pages", async () => {
    render(<DomainsTab title="Domains" domainsEnabled onDomainModeChanged={() => {}} />);
    await screen.findByTestId("domains-pager");
    fireEvent.click(screen.getByTestId("domains-sort-id"));
    fireEvent.click(screen.getByTestId("domains-sort-id"));
    expect(rowsOf("domains-list")[0]).toHaveAttribute("data-testid", "domain-row-dom_09999");
  });
});

describe("REQ-2367 Orgs tab with 10,000 orgs and 10,000 invite links", () => {
  it("draws at most one page of orgs, and its filter finds one on a later page", async () => {
    render(<OrgsTab title="Admin — Orgs" />);
    await screen.findByTestId("orgs-pager");
    expect(rowsOf("orgs-list").length).toBe(50);
    expect(screen.queryByTestId("org-row-org_09999")).toBeNull();
    fireEvent.change(screen.getByTestId("filter-input"), { target: { value: "org_09999" } });
    expect(screen.getByTestId("org-row-org_09999")).toBeInTheDocument();
  });

  it("draws at most one page of invite links, and its sort orders across pages", async () => {
    render(<OrgsTab title="Admin — Orgs" />);
    await screen.findByTestId("orgs-pager");
    fireEvent.click(screen.getByTestId("orgs-view-invites"));
    await screen.findByTestId("org-invites-pager");
    expect(document.querySelectorAll('[data-testid^="invite-row-"]').length).toBe(50);
    expect(screen.queryByTestId("invite-row-tok_09999")).toBeNull();
    fireEvent.click(screen.getByTestId("org-invites-sort-token"));
    fireEvent.click(screen.getByTestId("org-invites-sort-token"));
    expect(screen.getByTestId("invite-row-tok_09999")).toBeInTheDocument();
  });
});
