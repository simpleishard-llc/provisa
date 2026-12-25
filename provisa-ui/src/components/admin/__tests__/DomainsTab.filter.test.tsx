// Copyright (c) 2026 Kenneth Stott
// Canary: 0f6d2b84-91c3-4e7a-b5d8-2a4c6e9f1b37
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// The Domains filter finds a domain by every text its row shows, and a list the filter empties
// says nothing matches, never that no domain is defined.

import { beforeEach, describe, it, expect, vi } from "vitest";
import { fireEvent, render, screen, within } from "../../../test-utils/render";
import { expectFilterFindsEveryCell } from "../../../test-utils/listFilter";
import type { Domain, TagAssignment } from "../../../types/admin";

const domain = (over: Partial<Domain>): Domain => ({
  id: "sales",
  description: "Sales data",
  graphqlAlias: null,
  stewards: [],
  stewardField: { people: [], roles: [] },
  parentDomainId: null,
  effectiveStewards: [],
  isSystem: false,
  ...over,
});
const DOMAINS = [
  domain({ stewardField: { people: ["ada@example.test"], roles: ["sales_steward"] } }),
  domain({
    id: "emea_sales",
    description: "European sales",
    graphqlAlias: "emeaSales",
    parentDomainId: "sales",
    effectiveStewards: ["ada@example.test"],
  }),
];

vi.mock("../../../hooks/useAdminQueries", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../hooks/useAdminQueries")>()),
  useDomains: () => ({ domains: DOMAINS, loading: false, refetch: vi.fn() }),
  useRoles: () => ({ roles: [], loading: false, refetch: vi.fn() }),
  useCreateDomain: () => ({ createDomain: vi.fn() }),
  useDeleteDomain: () => ({ deleteDomain: vi.fn() }),
  useDeleteDomains: () => vi.fn(),
}));
// REQ-1377: technical and a tag of the org's own on sales; a table's tag is no domain's.
const on = (tagId: string, target: Partial<TagAssignment>) =>
  ({ tagId, ...target }) as TagAssignment;
const ASSIGNMENTS = [
  on("technical", { objectType: "domain", domainId: "sales" }),
  on("restricted", { objectType: "domain", domainId: "sales" }),
  on("entity:customer", { objectType: "domain", domainId: "sales" }),
  on("gold", { objectType: "table", tableId: 1 }),
];
vi.mock("../../../hooks/useTagQueries", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../hooks/useTagQueries")>()),
  useTagAssignments: () => ({ tagAssignments: ASSIGNMENTS, loading: false }),
}));
// REQ-2259: a tag's name is a link to a viewer who may open the Tags page.
const viewer = vi.hoisted(() => ({ capabilities: [] as string[] }));
vi.mock("../../../context/AuthContext", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../context/AuthContext")>()),
  useAuth: () => viewer,
}));
vi.mock("../settingsCards", () => ({
  ApolloSubgraphCard: () => null,
  DomainModeCard: () => null,
  NameClashPolicyCard: () => null,
  NamingConventionsCard: () => null,
  OrgProcessingCards: () => null,
}));

// REQ-2365: the default read roles card reads the org settings; this test covers the filter only.
vi.mock("../DefaultReadRolesCard", () => ({ DefaultReadRolesCard: () => null }));

import { entityHref } from "../../../lib/entityHref";
import { DomainsTab } from "../DomainsTab";

beforeEach(() => {
  viewer.capabilities = ["table_registration"];
});

describe("DomainsTab filter", () => {
  it("finds each domain by every text its row shows", async () => {
    render(<DomainsTab title="Domains" domainsEnabled onDomainModeChanged={() => {}} />);
    await screen.findByTestId("domain-row-emea_sales");
    await expectFilterFindsEveryCell(screen.getByTestId("domains-filter"), () =>
      screen.getByTestId("domains-list"),
    );
  });

  it("shows each domain's tags as badges, and finds a domain by one", async () => {
    render(<DomainsTab title="Domains" domainsEnabled onDomainModeChanged={() => {}} />);
    expect(await screen.findByRole("columnheader", { name: /^Tags/ })).toBeInTheDocument();
    expect(screen.getByTestId("domain-row-tags-sales")).toHaveTextContent(
      "technicalrestrictedentity:customer",
    );
    expect(screen.getByTestId("domain-row-tags-emea_sales")).toBeEmptyDOMElement();
    fireEvent.change(screen.getByTestId("domains-filter"), { target: { value: "restricted" } });
    expect(screen.getByTestId("domain-row-sales")).toBeInTheDocument();
    expect(screen.queryByTestId("domain-row-emea_sales")).toBeNull();
  });

  // REQ-2277 rule 6: as every object's name, a value of a parameterized tag at the tag it is of.
  it("links each tag badge to its tag, and names it plainly to a viewer who may not open it", async () => {
    const { unmount } = render(
      <DomainsTab title="Domains" domainsEnabled onDomainModeChanged={() => {}} />,
    );
    const links = within(await screen.findByTestId("domain-row-tags-sales")).getAllByRole("link");
    expect(links.map((a) => [a.textContent, a.getAttribute("href")])).toEqual([
      ["technical", entityHref("tag", "technical")],
      ["restricted", entityHref("tag", "restricted")],
      ["entity:customer", entityHref("tag", "entity")],
    ]);
    unmount();
    viewer.capabilities = [];
    render(<DomainsTab title="Domains" domainsEnabled onDomainModeChanged={() => {}} />);
    const plain = await screen.findByTestId("domain-row-tags-sales");
    expect(plain).toHaveTextContent("technicalrestrictedentity:customer");
    expect(within(plain).queryAllByRole("link")).toEqual([]);
  });

  it("says nothing matches when the filter empties the list", async () => {
    render(<DomainsTab title="Domains" domainsEnabled onDomainModeChanged={() => {}} />);
    await screen.findByTestId("domain-row-emea_sales");
    fireEvent.change(screen.getByTestId("domains-filter"), { target: { value: "no-such-domain" } });
    expect(screen.getByTestId("domains-empty")).toHaveTextContent("No domains match the filter");
  });
});
