// Copyright (c) 2026 Kenneth Stott
// Canary: b76c6b11-9072-4c5a-a2ee-59f8db5cacfa
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// Tour anchors (test-utils/tourAnchor): the steps on the Data Products page. The steps that open a
// product are offered only to an org holding one (tourPrerequisites.json: quality, publish); the
// new-product form is offered with none and with some.

import { beforeEach, describe, it, expect, vi } from "vitest";
import { render } from "../test-utils/render";
import { walkTourStep } from "../test-utils/tourAnchor";
import type { DataProduct } from "../types/admin";

// REQ-2127: the list and the panel core are read from the meta domain; the reads are held by
// their own tests (productCore.test.ts).
vi.mock("../pages/data-products/useProductCore", () => ({
  useMetaProducts: () => ({
    data: PRODUCTS.dataProducts,
    unreadable: false,
    error: null,
    loading: false,
    reload: vi.fn(),
  }),
  useProductCore: () => ({
    data: CORE,
    unreadable: false,
    error: null,
    loading: false,
    reload: vi.fn(),
  }),
  useMetaReader: () => null,
}));
vi.mock("../components/graph3d/OntologyGraph", () => ({
  ProductMapButton: () => null,
  OntologySnippet: () => null,
}));
vi.mock("../context/AuthContext", () => ({
  useAuth: () => ({
    capabilities: [],
    role: { id: "admin", capabilities: [] },
    // A role as the session holds it: its effective capabilities and domains (who owns a product).
    selectedRoles: [
      { id: "admin", effectiveCapabilities: ["data_product_rw"], domain_access: ["*"] },
    ],
    availableRoles: [{ id: "admin", capabilities: ["data_product_rw"] }],
  }),
}));
vi.mock("../hooks/useCapability", () => ({ useCapability: () => true }));
vi.mock("../api/actions", () => ({
  fetchActions: () => Promise.resolve({ functions: [] }),
  saveFunction: vi.fn(),
}));
// REQ-2158: the open product's ODCS contracts; none here.
vi.mock("../api/dataProductContracts", () => ({
  fetchProductContract: () => Promise.resolve({}),
  fetchContractVersions: () => Promise.resolve([]),
}));
vi.mock("../api/lineage", async (importOriginal) => ({
  // The module's pure helpers (isCheckerEntry, read by the Quality tab) as they are.
  ...(await importOriginal<typeof import("../api/lineage")>()),
  fetchProductLineage: () =>
    Promise.resolve({
      nodes: [],
      edges: [],
      outputs: [],
      members: [],
      inputs: [],
      consumers: [],
      dq: { expectations: [], promises: [], related: [], unattached: [] },
    }),
}));
vi.mock("../api/glossary", () => ({
  fetchRelatedGlossaryTerms: () => Promise.resolve([]),
}));
vi.mock("../components/lineage/LineageDag", () => ({ LineageDag: () => null }));

// One value per hook across renders: a fresh array each render reruns the page's effects forever.
const REFETCH = vi.fn();
const NONE: never[] = [];
const PET_HEALTH = [
  {
    id: "pet_health",
    domainId: "pet-store",
    name: "Pet Health",
    purpose: "Pet health records",
    limitations: "",
    usage: "",
    customProperties: {},
    owners: [],
    namedOwners: [],
  } as unknown as DataProduct,
];
// The pet store's product as the meta domain answers its panel: no members yet.
const CORE = {
  product: PET_HEALTH[0],
  tables: NONE,
  commands: NONE,
  queries: { graphql: "", sql: "", jsonapi: "" },
};
let PRODUCTS = {
  dataProducts: NONE as DataProduct[],
  loading: false,
  error: null,
  refetch: REFETCH,
};
const EMPTY = { loading: false, refetch: REFETCH };

vi.mock("../hooks/useDataProductMutations", () => ({
  useCreateDataProduct: () => ({ createDataProduct: vi.fn(), loading: false }),
  useUpdateDataProduct: () => ({ updateDataProduct: vi.fn(), loading: false }),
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
vi.mock("../hooks/useAdminQueries", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../hooks/useAdminQueries")>()),
  useDomains: () => ({ ...EMPTY, domains: NONE }),
  useTables: () => ({ ...EMPTY, tables: NONE }),
  useSources: () => ({ ...EMPTY, sources: NONE }),
  useRelationships: () => ({ ...EMPTY, relationships: NONE }),
  useRoles: () => ({ ...EMPTY, roles: NONE }),
  useUpdateTable: () => ({ updateTable: vi.fn(), loading: false }),
}));

import { DataProductsPage } from "../pages/DataProductsPage";

const STATES: Record<string, { products: DataProduct[]; steps: string[] }> = {
  "no data product": { products: NONE, steps: ["stepProductForm"] },
  "the pet store's product": {
    products: PET_HEALTH,
    steps: ["stepQualityProduct", "stepDataProducts", "stepProductForm"],
  },
};

describe("the tour's steps on the Data Products page", () => {
  for (const [name, { products, steps }] of Object.entries(STATES)) {
    describe(name, () => {
      beforeEach(() => {
        localStorage.clear();
        PRODUCTS = { dataProducts: products, loading: false, error: null, refetch: REFETCH };
      });
      for (const key of steps) {
        it(`finds ${key}'s anchor`, async () => {
          render(<DataProductsPage />, { initialEntries: ["/data-products"] });
          expect(await walkTourStep(key)).toBeInTheDocument();
        });
      }
    });
  }
});
