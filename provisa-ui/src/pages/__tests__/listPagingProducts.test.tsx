// Copyright (c) 2026 Kenneth Stott
// Canary: fa31c685-8e93-4ce6-a7f5-56ac7a0bfe7a
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2367: the Data Products page holds 10,000 products and draws one page of rows; its filter
// and sort run over all of them.

import { describe, it, expect, vi } from "vitest";
import { fireEvent, render, screen } from "../../test-utils/render";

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

const COUNT = 10_000;
const products = Array.from({ length: COUNT }, (_, i) => ({
  id: `prod_${String(i).padStart(5, "0")}`,
  domainId: "care",
  name: `Product ${i}`,
  purpose: `product number ${i}`,
  limitations: "",
  usage: "",
  customProperties: {},
  owners: ["vera"],
  namedOwners: [{ principal: "vera", kind: "person" as const }],
}));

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

const rows = () => document.querySelectorAll("tbody tr.list-row");

describe("REQ-2367 DataProductsPage with 10,000 products", () => {
  it("draws at most one page of rows", async () => {
    render(<DataProductsPage />);
    await screen.findByTestId("data-products-pager");
    expect(rows().length).toBe(50);
  });

  it("its filter finds a product on a later page", async () => {
    render(<DataProductsPage />);
    await screen.findByTestId("data-products-pager");
    expect(screen.queryByTestId("data-products-row-prod_09999")).toBeNull();
    fireEvent.change(screen.getByTestId("filter-input"), { target: { value: "prod_09999" } });
    expect(screen.getByTestId("data-products-row-prod_09999")).toBeInTheDocument();
  });

  it("its sort orders across pages", async () => {
    render(<DataProductsPage />);
    await screen.findByTestId("data-products-pager");
    fireEvent.click(screen.getByTestId("data-products-sort-id"));
    fireEvent.click(screen.getByTestId("data-products-sort-id"));
    expect(rows()[0]).toHaveAttribute("data-testid", "data-products-row-prod_09999");
    expect(rows().length).toBe(50);
  });
});
