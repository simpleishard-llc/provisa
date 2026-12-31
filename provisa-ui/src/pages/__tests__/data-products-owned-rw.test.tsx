// Copyright (c) 2026 Kenneth Stott
// Canary: c1395c22-e090-4f5f-b04d-1d4711c3d894
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2188, REQ-2219 (amended 2026-11-23): RW from an Owner field reaches the products naming the
// signed-in person among their owners; a holder of data_product_rw sees the owner's view of every
// product.

import { describe, it, expect, vi } from "vitest";
import { render, screen } from "../../test-utils/render";

// REQ-2127: the list and the panel core are read from the meta domain; the reads are held by
// their own tests (productCore.test.ts).
vi.mock("../data-products/useProductCore", () => ({
  useMetaProducts: () => ({
    data: products,
    unreadable: false,
    error: null,
    loading: false,
    reload: vi.fn(),
  }),
  useProductCore: () => ({
    data: null,
    unreadable: false,
    error: null,
    loading: false,
    reload: vi.fn(),
  }),
  useMetaReader: () => null,
}));
vi.mock("../../components/graph3d/OntologyGraph", () => ({
  ProductMapButton: () => null,
  OntologySnippet: () => null,
}));
// The caller, vera, acts as vet_lead, which inherits data_product_owner: she is named among
// pet_health's owners, not workforce_ops's.
vi.mock("../../context/AuthContext", () => ({
  useAuth: () => ({
    capabilities: [],
    userId: "vera",
    role: { id: "vet_lead", capabilities: [] },
    selectedRoles: [
      {
        id: "vet_lead",
        parents: ["care_owner"],
        // REQ-1659: product read in the products' domains, so both are listed.
        effectiveCapabilities: ["data_product_read"],
        domain_access: ["care", "ops"],
      },
    ],
    availableRoles: [{ id: "vet_lead", parents: ["care_owner"] }],
  }),
}));
// data_product_rw that no role of the caller holds of its own: an Owner field gave it.
vi.mock("../../hooks/useCapability", () => ({
  useCapability: (cap: string) => cap === "data_product_rw",
}));
vi.mock("../../api/actions", () => ({
  fetchActions: () => Promise.resolve({ functions: [] }),
  saveFunction: vi.fn(),
}));
// REQ-2158: the open product's ODCS contracts; none here.
vi.mock("../../api/dataProductContracts", () => ({
  fetchProductContract: () => Promise.resolve({}),
  fetchContractVersions: () => Promise.resolve([]),
}));
vi.mock("../../api/lineage", () => ({
  fetchProductLineage: () =>
    Promise.resolve({
      nodes: [],
      edges: [],
      outputs: [],
      members: [],
      inputs: [],
      dq: { expectations: [], promises: [], related: [], unattached: [] },
    }),
}));
vi.mock("../../api/glossary", () => ({
  fetchRelatedGlossaryTerms: () => Promise.resolve([]),
}));
vi.mock("../data-products/DataProductDetailPanel", () => ({
  DataProductDetailPanel: (props: {
    p: { id: string };
    canEdit: boolean;
    canDelete: boolean;
    owner: boolean;
  }) => (
    <div
      data-testid={`panel-${props.p.id}`}
      data-edit={String(props.canEdit)}
      data-delete={String(props.canDelete)}
      data-owner={String(props.owner)}
    />
  ),
}));

const products = [
  {
    id: "pet_health",
    domainId: "care",
    name: "Pet Health",
    purpose: "Pet health records",
    limitations: "",
    usage: "",
    customProperties: {},
    owners: ["vera"],
    namedOwners: [{ principal: "vera", kind: "person" as const }],
  },
  {
    id: "workforce_ops",
    domainId: "ops",
    name: "Workforce Ops",
    purpose: "Shelter staffing",
    limitations: "",
    usage: "",
    customProperties: {},
    owners: ["sam"],
    namedOwners: [{ principal: "sam", kind: "person" as const }],
  },
];

// One stable empty list: the page's related-terms effect depends on `tables`, and a fresh array
// per render would re-fire it forever (the real hook hands back Apollo's cached reference).
const none: never[] = [];
const DOMAINS = [{ id: "care", description: "" }];
const saves = vi.hoisted(() => ({
  create: vi.fn<(input: Record<string, unknown>) => Promise<Record<string, unknown>>>(),
  update: vi.fn<(input: Record<string, unknown>) => Promise<Record<string, unknown>>>(),
}));

vi.mock("../../hooks/useDataProductMutations", () => ({
  useCreateDataProduct: () => ({ createDataProduct: saves.create, loading: false }),
  useUpdateDataProduct: () => ({ updateDataProduct: saves.update, loading: false }),
  useDeleteDataProduct: () => ({ deleteDataProduct: vi.fn(), loading: false }),
  useDeleteDataProducts: () => vi.fn(),
  useSetDataProductMembers: () => ({ setDataProductMembers: vi.fn(), loading: false }),
  useDataProductFindings: () => ({ findings: new Map(), refetch: vi.fn(), error: undefined }),
  useDataProductStatus: () => ({
    publish: vi.fn(),
    deprecate: vi.fn(),
    retire: vi.fn(),
    restore: vi.fn(),
  }),
}));

vi.mock("../../hooks/useAdminQueries", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../hooks/useAdminQueries")>()),
  useDomains: () => ({ domains: DOMAINS, loading: false, refetch: vi.fn() }),
  useTables: () => ({ tables: none, loading: false, refetch: vi.fn() }),
  useSources: () => ({ sources: none, loading: false, refetch: vi.fn() }),
  useRelationships: () => ({ relationships: none, loading: false, refetch: vi.fn() }),
  useRoles: () => ({ roles: none, loading: false, refetch: vi.fn() }),
  useUpdateTable: () => ({ updateTable: vi.fn(), loading: false }),
}));

import { DataProductsPage } from "../DataProductsPage";

describe("editing a product with RW from an Owner field (REQ-2188)", () => {
  it("edits and deletes the product naming the caller among its owners", async () => {
    render(<DataProductsPage />, { initialEntries: ["/data-products?product=pet_health"] });
    const panel = await screen.findByTestId("panel-pet_health");
    expect(panel).toHaveAttribute("data-edit", "true");
    expect(panel).toHaveAttribute("data-delete", "true");
    expect(panel).toHaveAttribute("data-owner", "true");
  });

  it("edits no product not naming the caller, and sees the owner's view of it", async () => {
    render(<DataProductsPage />, { initialEntries: ["/data-products?product=workforce_ops"] });
    const panel = await screen.findByTestId("panel-workforce_ops");
    expect(panel).toHaveAttribute("data-edit", "false");
    expect(panel).toHaveAttribute("data-delete", "false");
    expect(panel).toHaveAttribute("data-owner", "true");
  });
});
