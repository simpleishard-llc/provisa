// Copyright (c) 2026 Kenneth Stott
// Canary: 79b60b1e-6b8c-4966-9851-e12fc75e49a7
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

/**
 * REQ-2180, REQ-2277 (amended 2026-12-24, ONE FILTER, THEN PILLS): the products list's one filter
 * matches the products' tags, parameterized ones included (residency:eu, risk:high), as it matches
 * every other text of the row; To review is a pill beside the status pills.
 */

import { describe, it, expect, vi, beforeEach } from "vitest";
import userEvent from "@testing-library/user-event";
import { fireEvent, render, screen, waitFor, within } from "../../test-utils/render";
import i18n from "../../i18n";
import { setStored } from "../../lib/browserStorage";

// REQ-2127: the list and the panel core are read from the meta domain; the reads are held by
// their own tests (productCore.test.ts).
vi.mock("../data-products/useProductCore", () => ({
  useMetaProducts: () => ({
    data: metaRead.unreadable ? null : products,
    unreadable: metaRead.unreadable,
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
    role: { id: "admin", capabilities: [] },
    selectedRoles: [
      { id: "admin", effectiveCapabilities: ["data_product_read"], domain_access: ["*"] },
    ],
    availableRoles: [],
  }),
}));
vi.mock("../../hooks/useCapability", () => ({
  useCapability: () => false,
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
  DataProductDetailPanel: ({ p }: { p: { id: string } }) => (
    <div data-testid="detail-panel">{p.id}</div>
  ),
}));

// Whether the acting role reads the meta domain's product list.
const metaRead = vi.hoisted(() => ({ unreadable: false }));

// REQ-2146: Pet Health has a finding; Workforce Ops has none.
const FINDINGS = new Map([
  [
    "pet_health",
    [{ kind: "no_owner", code: "data_product.finding.no_owner", message: "", params: {} }],
  ],
]);

const products = [
  {
    id: "eu_customers",
    domainId: "sales",
    name: "EU Customers",
    status: "live",
    owners: [],
    namedOwners: [],
    purpose: "Customers resident in the EU",
    limitations: "",
    usage: "",
    customProperties: {},
  },
  {
    id: "pet_health",
    domainId: "care",
    name: "Pet Health",
    status: "live",
    owners: [],
    namedOwners: [],
    purpose: "Pet health records",
    limitations: "",
    usage: "",
    customProperties: {},
  },
  {
    id: "workforce_ops",
    domainId: "ops",
    name: "Workforce Ops",
    status: "draft",
    owners: [],
    namedOwners: [],
    purpose: "Shelter staffing",
    limitations: "",
    usage: "",
    customProperties: {},
  },
];

// One stable empty list: the page's related-terms effect depends on `tables`, and a fresh array
// per render would re-fire it forever (the real hook hands back Apollo's cached reference).
const none: never[] = [];

vi.mock("../../hooks/useDataProductMutations", () => ({
  useCreateDataProduct: () => ({ createDataProduct: vi.fn(), loading: false }),
  useUpdateDataProduct: () => ({ updateDataProduct: vi.fn(), loading: false }),
  useDeleteDataProduct: () => ({ deleteDataProduct: vi.fn(), loading: false }),
  useDeleteDataProducts: () => vi.fn(),
  useSetDataProductMembers: () => ({ setDataProductMembers: vi.fn(), loading: false }),
  useDataProductFindings: () => ({ findings: FINDINGS, refetch: vi.fn(), error: undefined }),
  useDataProductStatus: () => ({
    publish: vi.fn(),
    deprecate: vi.fn(),
    retire: vi.fn(),
    restore: vi.fn(),
  }),
}));

vi.mock("../../hooks/useAdminQueries", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../hooks/useAdminQueries")>()),
  useDomains: () => ({ domains: none, loading: false, refetch: vi.fn() }),
  useTables: () => ({ tables: none, loading: false, refetch: vi.fn() }),
  useSources: () => ({ sources: none, loading: false, refetch: vi.fn() }),
  useRelationships: () => ({ relationships: none, loading: false, refetch: vi.fn() }),
  useRoles: () => ({ roles: none, loading: false, refetch: vi.fn() }),
  useUpdateTable: () => ({ updateTable: vi.fn(), loading: false }),
}));

// Each product's tags: EU Customers residency:eu and risk:high; Pet Health risk:high; Workforce
// Ops none. A table's tag is no product's.
vi.mock("../../hooks/useTagQueries", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../hooks/useTagQueries")>()),
  useTagAssignments: () => ({
    tagAssignments: ASSIGNMENTS,
    loading: false,
    error: undefined,
    refetch: vi.fn(),
  }),
}));
const ASSIGNMENTS = [
  { tagId: "residency:eu", objectType: "product", productId: "eu_customers" },
  { tagId: "risk:high", objectType: "product", productId: "eu_customers" },
  { tagId: "risk:high", objectType: "product", productId: "pet_health" },
  { tagId: "pii", objectType: "table", tableId: 4 },
];

import { DataProductsPage } from "../DataProductsPage";

const listed = () =>
  ["eu_customers", "pet_health", "workforce_ops"].filter(
    (id) => screen.queryByTestId(`data-products-row-${id}`) !== null,
  );

const filterBy = (text: string) =>
  fireEvent.change(screen.getByPlaceholderText(i18n.t("dataProductsTab.filterPlaceholder")), {
    target: { value: text },
  });

describe("the Data Products list's filter", () => {
  beforeEach(() => {
    localStorage.clear();
    metaRead.unreadable = false;
  });

  it("matches a product's tags, a parameterized one with its value", async () => {
    render(<DataProductsPage />, { initialEntries: ["/data-products"] });
    await waitFor(() => expect(listed()).toHaveLength(3));
    filterBy("risk:high");
    expect(listed()).toEqual(["eu_customers", "pet_health"]);
    filterBy("risk:high residency:eu");
    expect(listed()).toEqual(["eu_customers"]);
    // A table's tag is no product's.
    filterBy("pii");
    expect(listed()).toEqual([]);
  });

  it("is the only filter box: no tag box, no second row", async () => {
    render(<DataProductsPage />, { initialEntries: ["/data-products"] });
    await waitFor(() => expect(listed()).toHaveLength(3));
    expect(screen.queryByTestId("data-products-tag-facet")).toBeNull();
    expect(screen.queryByRole("combobox", { name: "Tags" })).toBeNull();
    expect(
      within(screen.getByTestId("filter-line")).getByTestId("data-products-counts-to-review"),
    ).toBeInTheDocument();
  });
});

describe("the Data Products list's To review pill", () => {
  beforeEach(() => {
    localStorage.clear();
    metaRead.unreadable = false;
  });
  const pill = () =>
    within(screen.getByTestId("data-products-counts-to-review")).getByRole("checkbox");

  it("counts the products to review, last of the pills, and narrows to them", async () => {
    render(<DataProductsPage />, { initialEntries: ["/data-products"] });
    await waitFor(() => expect(listed()).toHaveLength(3));
    expect(screen.getByTestId("data-products-counts-to-review")).toHaveTextContent("To review1");
    const pills = within(screen.getByTestId("data-products-counts")).getAllByRole("checkbox");
    expect(pills.at(-1)).toBe(pill());
    await userEvent.click(pill());
    expect(pill()).toBeChecked();
    expect(listed()).toEqual(["pet_health"]);
    await userEvent.click(pill());
    expect(listed()).toHaveLength(3);
  });

  it("is switched by itself and combines with the status chosen", async () => {
    render(<DataProductsPage />, { initialEntries: ["/data-products?status=live"] });
    await waitFor(() => expect(listed()).toEqual(["eu_customers", "pet_health"]));
    await userEvent.click(pill());
    expect(listed()).toEqual(["pet_health"]);
    const strip = within(screen.getByTestId("data-products-counts"));
    expect(strip.getByRole("checkbox", { name: /Live/ })).toBeChecked();
    await userEvent.click(strip.getByRole("checkbox", { name: /All/ }));
    expect(pill()).toBeChecked();
    expect(listed()).toEqual(["pet_health"]);
  });

  it("is not drawn when nothing is to be reviewed, unless it is on", async () => {
    render(<DataProductsPage />, { initialEntries: ["/data-products?status=draft"] });
    await waitFor(() => expect(listed()).toEqual(["workforce_ops"]));
    expect(screen.queryByTestId("data-products-counts-to-review")).toBeNull();
  });

  it("reopens on when it was left on, shown at zero", async () => {
    setStored("provisa.data_products.toReview", "true");
    render(<DataProductsPage />, { initialEntries: ["/data-products?status=draft"] });
    await waitFor(() => expect(pill()).toBeChecked());
    expect(screen.getByTestId("data-products-counts-to-review")).toHaveTextContent("To review0");
    expect(listed()).toEqual([]);
  });
});

// REQ-2277 (amended 2026-12-20): the status strip counts each lifecycle status and narrows to one.
describe("the Data Products list's status strip", () => {
  beforeEach(() => {
    localStorage.clear();
    metaRead.unreadable = false;
  });

  it("counts every product and each status it has", async () => {
    render(<DataProductsPage />, { initialEntries: ["/data-products"] });
    await waitFor(() => expect(listed()).toHaveLength(3));
    const strip = screen.getByTestId("data-products-counts");
    expect(within(strip).getByTestId("data-products-counts-total")).toHaveTextContent("All3");
    expect(within(strip).getByTestId("data-products-counts-live")).toHaveTextContent("Live2");
    expect(within(strip).getByTestId("data-products-counts-draft")).toHaveTextContent("Draft1");
    // A status no product has shows no pill (REQ-2277, amended 2026-12-20).
    expect(within(strip).queryByTestId("data-products-counts-retired")).not.toBeInTheDocument();
  });

  it("lists only the products of a status chip, named in the URL", async () => {
    render(<DataProductsPage />, { initialEntries: ["/data-products?status=draft"] });
    await waitFor(() => expect(listed()).toEqual(["workforce_ops"]));
    const strip = screen.getByTestId("data-products-counts");
    expect(within(strip).getByRole("checkbox", { name: /Draft/ })).toBeChecked();
    await userEvent.click(within(strip).getByRole("checkbox", { name: /All/ }));
    await waitFor(() => expect(listed()).toHaveLength(3));
  });
});

describe("the Data Products list's empty text", () => {
  beforeEach(() => {
    localStorage.clear();
    metaRead.unreadable = false;
  });

  it("says nothing of products existing when the role cannot read them", async () => {
    metaRead.unreadable = true;
    render(<DataProductsPage />, { initialEntries: ["/data-products"] });
    await screen.findByTestId("data-products-unreadable");
    expect(screen.queryByTestId("data-products-empty")).toBeNull();
  });
});
