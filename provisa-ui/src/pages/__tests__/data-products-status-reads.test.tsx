// Copyright (c) 2026 Kenneth Stott
// Canary: 5d0b7c1e-9a24-4f3b-8e61-2c7a4f90d8b3
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.

/**
 * REQ-1634 STATUS: what a status change reads again. Publishing, deprecating and restoring change
 * a product's status and nothing it is drawn from, so the page reads the products, their findings
 * and the panel's core again, and nothing else: the tables (every registered table), the commands,
 * the lineage and the contracts are what a retirement changes, by moving the members to the
 * successor, so only a retirement reads them again.
 */

import { describe, it, expect, vi, beforeEach } from "vitest";
import { fireEvent, render, screen, waitFor } from "../../test-utils/render";

const fetchProductContract = vi.fn((_id: string, _member: string) => Promise.resolve({}));
const fetchProductLineage = vi.fn(() =>
  Promise.resolve({
    nodes: [],
    edges: [],
    outputs: [],
    members: [],
    inputs: [],
    dq: { expectations: [], promises: [], related: [], unattached: [] },
  }),
);
const fetchActions = vi.fn(() => Promise.resolve({ functions: [] }));
const refetchTables = vi.fn(() => Promise.resolve());
const reloadProducts = vi.fn();
const refetchFindings = vi.fn(() => Promise.resolve());
let coreData: unknown = null;

vi.mock("../data-products/useProductCore", () => ({
  useMetaProducts: () => ({
    data: products,
    unreadable: false,
    error: null,
    loading: false,
    reload: reloadProducts,
  }),
  useProductCore: () => ({
    data: coreData,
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
    // REQ-1659: product read in every domain, so every product is listed whatever its status.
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
  fetchActions: () => fetchActions(),
  saveFunction: vi.fn(),
}));
vi.mock("../../api/dataProductContracts", () => ({
  fetchProductContract: (id: string, member: string) => fetchProductContract(id, member),
  fetchContractVersions: () => Promise.resolve([]),
}));
vi.mock("../../api/lineage", () => ({
  fetchProductLineage: () => fetchProductLineage(),
}));
vi.mock("../../api/glossary", () => ({
  fetchRelatedGlossaryTerms: () => Promise.resolve([]),
}));
vi.mock("../data-products/DataProductDetailPanel", () => ({
  DataProductDetailPanel: ({
    p,
    onStatusChanged,
    contractsVersion,
  }: {
    p: { id: string };
    onStatusChanged: (message: string, membersMoved: boolean) => void;
    contractsVersion: number;
  }) => (
    // REQ-2158: each open contract row reads its contract again when this version changes.
    <div data-testid="detail-panel" data-contracts-version={contractsVersion}>
      {p.id}
      <button data-testid="published" onClick={() => onStatusChanged("published", false)} />
      <button data-testid="retired" onClick={() => onStatusChanged("retired", true)} />
    </div>
  ),
}));

const products = [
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
];

const none: never[] = [];

vi.mock("../../hooks/useDataProductMutations", () => ({
  useCreateDataProduct: () => ({ createDataProduct: vi.fn(), loading: false }),
  useUpdateDataProduct: () => ({ updateDataProduct: vi.fn(), loading: false }),
  useDeleteDataProduct: () => ({ deleteDataProduct: vi.fn(), loading: false }),
  useDeleteDataProducts: () => vi.fn(),
  useSetDataProductMembers: () => ({ setDataProductMembers: vi.fn(), loading: false }),
  useDataProductFindings: () => ({
    findings: new Map(),
    refetch: refetchFindings,
    error: undefined,
  }),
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
  useTables: () => ({ tables: none, loading: false, refetch: refetchTables }),
  useSources: () => ({ sources: none, loading: false, refetch: vi.fn() }),
  useRelationships: () => ({ relationships: none, loading: false, refetch: vi.fn() }),
  useRoles: () => ({ roles: none, loading: false, refetch: vi.fn() }),
  useUpdateTable: () => ({ updateTable: vi.fn(), loading: false }),
}));

import { DataProductsPage } from "../DataProductsPage";

const member = (contract: unknown) => ({
  id: 7,
  sourceId: "pg",
  domainId: "care",
  schemaName: "public",
  tableName: "pets",
  alias: null,
  description: null,
  dqContract: null,
  contract,
});

const core = (tables: unknown[]) => ({
  product: products[0],
  tables,
  queries: { graphql: "", sql: "", jsonapi: "" },
});

const reads = [
  fetchProductContract,
  fetchProductLineage,
  fetchActions,
  refetchTables,
  reloadProducts,
  refetchFindings,
];

async function opened() {
  coreData = core([member({ version: "1.0.0", status: "active" })]);
  render(<DataProductsPage />, { initialEntries: ["/data-products?product=pet_health"] });
  await screen.findByTestId("detail-panel");
  await waitFor(() => expect(fetchProductLineage).toHaveBeenCalledTimes(1));
  await waitFor(() => expect(fetchActions).toHaveBeenCalledTimes(1));
  for (const read of reads) read.mockClear();
}

describe("a status change's reads (REQ-1634 STATUS)", () => {
  beforeEach(() => {
    localStorage.clear();
    for (const read of reads) read.mockClear();
  });

  it("reads the products and their findings, not the tables, commands, lineage or contracts", async () => {
    await opened();
    fireEvent.click(screen.getByTestId("published"));
    await waitFor(() => expect(reloadProducts).toHaveBeenCalledTimes(1));
    expect(refetchFindings).toHaveBeenCalledTimes(1);
    await new Promise((r) => setTimeout(r, 0));
    expect(refetchTables).not.toHaveBeenCalled();
    expect(fetchActions).not.toHaveBeenCalled();
    expect(fetchProductLineage).not.toHaveBeenCalled();
    // The open contract rows are not asked to read their contracts again.
    expect(screen.getByTestId("detail-panel")).toHaveAttribute("data-contracts-version", "0");
    expect(fetchProductContract).not.toHaveBeenCalled();
  });

  it("after a retirement, which moves the members, reads them all again", async () => {
    await opened();
    fireEvent.click(screen.getByTestId("retired"));
    await waitFor(() => expect(fetchProductLineage).toHaveBeenCalledTimes(1));
    // The open contract rows read their contracts again.
    await waitFor(() =>
      expect(screen.getByTestId("detail-panel")).toHaveAttribute("data-contracts-version", "1"),
    );
    expect(reloadProducts).toHaveBeenCalledTimes(1);
    expect(refetchFindings).toHaveBeenCalledTimes(1);
    expect(refetchTables).toHaveBeenCalledTimes(1);
    expect(fetchActions).toHaveBeenCalledTimes(1);
  });
});
