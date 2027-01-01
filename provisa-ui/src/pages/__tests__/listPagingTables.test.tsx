// Copyright (c) 2026 Kenneth Stott
// Canary: 60ddaaf3-8d46-4457-a4f4-f43ff76e3a2f
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2367: the Tables page holds 10,000 tables and draws one page of rows; its filter and sort
// run over all of them.

import { describe, it, expect, vi } from "vitest";
import { fireEvent, render, screen } from "../../test-utils/render";
import type { RegisteredTable, RoleTtl } from "../../types/admin";

vi.mock("react-router-dom", async (importOriginal) => ({
  ...(await importOriginal<typeof import("react-router-dom")>()),
  useNavigate: () => vi.fn(),
}));

// One Set for every render, as the provider's state is: a new one each render re-runs every
// effect that depends on it, and one whose answer re-renders the page then runs without end.
const checkedDomains = vi.hoisted(() => new Set<string>());
vi.mock("../../context/DomainFilterContext", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../context/DomainFilterContext")>()),
  useDomainFilter: () => ({
    checkedDomains,
    domains: [],
    domainsEnabled: false,
    setDomains: vi.fn(),
    selectedDomain: null,
    setSelectedDomain: vi.fn(),
    toggleDomain: vi.fn(),
    ensureDomainChecked: vi.fn(),
  }),
}));

vi.mock("../../context/AuthContext", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../context/AuthContext")>()),
  useAuth: () => ({
    role: null,
    selectedRoles: [],
    capabilities: [],
    actingRoles: null,
    domainAccess: [],
  }),
}));

// The table editor sees every table (a reader is shown only the domains its roles reach).
vi.mock("../../hooks/useCapability", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../hooks/useCapability")>()),
  useCapability: () => true,
}));

vi.mock("../../api/admin", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../api/admin")>()),
  fetchSettings: vi.fn().mockResolvedValue({
    redirect: { enabled: false, threshold: 10000, default_format: "json", ttl: 3600 },
    sampling: { default_sample_size: 1000 },
    cache: { default_ttl: 300 },
    naming: { domain_prefix: false, convention: "none" },
  }),
}));

vi.mock("../../hooks/useRegionQueries", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../hooks/useRegionQueries")>()),
  useRegionChoices: () => ({ regions: [], connected: null, error: null }),
}));

vi.mock("../../hooks/useAdminOpsQueries", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../hooks/useAdminOpsQueries")>()),
  usePurgeCacheByTable: () => ({ purgeCacheByTable: vi.fn(), loading: false }),
  useUpdateTableRoleTtl: () => ({ updateTableRoleTtl: vi.fn(), loading: false }),
  useReplicaBuilds: () => ({ replicaBuilds: null }),
}));

function table(
  id: number,
  tableName: string,
  overrides: Partial<RegisteredTable> = {},
): RegisteredTable {
  const serving = "cache" as const;
  return {
    id,
    version: 1,
    sourceId: "sales-pg",
    domainId: "sales",
    schemaName: "sales",
    tableName,
    alias: null,
    sqlSchema: null,
    sqlName: null,
    rootFields: { selectByPk: null, selectAggregate: null },
    description: null,
    registeredAt: "2026-11-01T00:00:00+00:00",
    cacheTtl: 60,
    roleTtl: [] as RoleTtl[],
    pagingKind: null,
    pagination: null,
    pagingCeilingRows: null,
    replicate: null,
    region: null,
    withdrawn: false,
    sourceWithdrawn: false,
    rowMaterialize: false,
    loadProtected: null,
    offPeakWindow: null,
    offPeakTz: null,
    refreshPolicySummary: { text: serving, serving, warning: null },
    gqlNamingConvention: null,
    watermarkColumn: null,
    changeSignal: null,
    probeQuery: null,
    probeType: null,
    freshnessCommand: null,
    freshnessUnknown: null,
    columns: [],
    writeGrants: [],
    uniqueConstraints: [],
    computedColumns: [],
    graphqlFieldName: null,
    timeTravel: null,
    dqDataset: null,
    qualityCheckers: [],
    apiEndpoint: null,
    apiEndpointError: null,
    viewSql: null,
    dqContract: null,
    materialize: false,
    mvRefreshInterval: 0,
    mvDebounceQuiet: 0,
    mvDebounceMaxDelay: 0,
    pushDebounceQuiet: 0,
    pushDebounceMaxDelay: 5,
    mvConsistency: "shared",
    mvPreprocess: null,
    mvHoldOnFailingChecks: false,
    mdmMapping: false,
    businessKey: [],
    validTime: null,
    recordedTime: null,
    mvPersist: "replace",
    mvPrimaryKey: [],
    mvIncremental: false,
    mvRebuildEvery: null,
    incrementalOption: { available: true, code: null, reason: null },
    mvCalendar: null,
    mvGrain: null,
    mvAllowedLateness: 0,
    mvExpectedEvents: null,
    mvBusinessDayGrain: false,
    productIds: [],
    enableAggregates: false,
    enableGroupBy: false,
    approvalHook: false,
    canDeployToDb: false,
    writeOps: ["delete", "insert", "update"],
    live: null,
    implicitMeasures: [],
    implicitDimensions: [],
    derivedTags: [],
    ...overrides,
  };
}

const COUNT = 10_000;
const TABLES = Array.from({ length: COUNT }, (_, i) =>
  table(i + 1, `t_${String(i).padStart(5, "0")}`),
);

vi.mock("../../hooks/useAdminQueries", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../hooks/useAdminQueries")>()),
  useTableDetails: () => ({
    tables: TABLES,
    loading: false,
    error: null,
    refetch: async () => ({}),
  }),
  useSources: () => ({ sources: [], loading: false, refetch: async () => ({}) }),
  useDomains: () => ({ domains: [], loading: false, refetch: async () => ({}) }),
  useRoles: () => ({ roles: [], loading: false, refetch: async () => ({}) }),
  useDataProducts: () => ({ dataProducts: [], loading: false, refetch: async () => ({}) }),
  useListedNames: () => [],
  useAllRelationships: () => ({ relationships: [], loading: false, refetch: async () => ({}) }),
  useAvailableColumnsMetadataLazy: () => ({
    fetchColumns: async () => [],
    late: null,
    starting: false,
    startingTimedOut: false,
  }),
  useRefreshPolicyPreview: () => async () => null,
  useUpdateTable: () => ({ updateTable: vi.fn(), loading: false }),
  useGenerateTableDescription: () => ({ generateTableDescription: vi.fn() }),
  useGenerateColumnDescription: () => ({ generateColumnDescription: vi.fn() }),
  useColumnDependents: () => vi.fn(),
  useDeleteTable: () => ({ deleteTable: vi.fn() }),
  useDeleteTables: () => vi.fn(),
  useDeployViewToDb: () => ({ deployViewToDb: vi.fn() }),
  useSuggestTableAlias: () => ({ suggestTableAlias: vi.fn() }),
  useForceRegen: () => ({ forceRegen: vi.fn() }),
}));

vi.mock("../../api/productSuggestions", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../api/productSuggestions")>()),
  suggestionCounts: async () => [],
}));

import { TablesPage } from "../TablesPage";

const rows = () => document.querySelectorAll("tbody tr.list-row");
const row = (name: string) => document.querySelector(`[data-table-row="sales-pg.${name}"]`);

describe("REQ-2367 TablesPage with 10,000 tables", () => {
  it("draws at most one page of rows", async () => {
    render(<TablesPage />);
    await screen.findByTestId("tables-list");
    expect(rows().length).toBe(50);
    expect(screen.getByTestId("tables-pager")).toBeInTheDocument();
  });

  it("its filter finds a table on a later page", async () => {
    render(<TablesPage />);
    await screen.findByTestId("tables-list");
    expect(row("t_09999")).toBeNull();
    fireEvent.change(screen.getByTestId("filter-input"), { target: { value: "t_09999" } });
    expect(row("t_09999")).not.toBeNull();
  });

  it("its sort orders across pages", async () => {
    render(<TablesPage />);
    await screen.findByTestId("tables-list");
    fireEvent.click(screen.getByTestId("tables-sort-table"));
    fireEvent.click(screen.getByTestId("tables-sort-table"));
    expect(rows()[0]).toHaveAttribute("data-table-row", "sales-pg.t_09999");
    expect(rows().length).toBe(50);
  });
});
