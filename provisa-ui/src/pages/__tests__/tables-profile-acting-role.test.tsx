// Copyright (c) 2026 Kenneth Stott
// Canary: e5339a14-ac3c-45fb-b9ae-d732251e2429
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// The Tables page is a list with a detail panel on its right: selecting a table shows it there,
// editing happens there, and the create forms open there. Nothing opens inside the list.

import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, waitFor, within } from "../../test-utils/render";
import userEvent from "@testing-library/user-event";
import type { RegisteredTable, RoleTtl } from "../../types/admin";

// One Set for every render, as the provider's state is: a new one each render re-runs every
// effect that depends on it, and one whose answer re-renders the page then runs without end.
const checkedDomains = vi.hoisted(() => new Set<string>());
vi.mock("../../context/DomainFilterContext", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../context/DomainFilterContext")>()),
  useDomainFilter: () => ({
    checkedDomains,
    domains: [],
    domainsEnabled: true,
    setDomains: vi.fn(),
    selectedDomain: null,
    setSelectedDomain: vi.fn(),
    toggleDomain: vi.fn(),
  }),
}));

vi.mock("../../context/AuthContext", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../context/AuthContext")>()),
  useAuth: () => ({
    role: { id: "analyst" },
    // "Role: All": the user acts as both roles they hold.
    selectedRoles: [
      { id: "analyst", effectiveCapabilities: [], effectiveResidencyValues: [] },
      { id: "trader", effectiveCapabilities: [], effectiveResidencyValues: [] },
    ],
    actingRoles: "analyst,trader",
    // REQ-1944: the table editor's right -- without it the page is the governance-only view.
    capabilities: ["admin", "table_registration"],
    domainAccess: ["*"],
  }),
}));

vi.mock("../../components/admin/FilterInput", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../components/admin/FilterInput")>()),
  FilterInput: () => null,
}));

const profileTable = vi.fn().mockResolvedValue({ columns: [], rows: [], rowCount: 0 });
const previewTable = vi.fn().mockResolvedValue({
  columns: ["id"],
  rows: [{ id: 41 }],
  rowCount: 1,
});

vi.mock("../../api/admin", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../api/admin")>()),
  profileTable: (...args: unknown[]) => profileTable(...args),
  previewTable: (...args: unknown[]) => previewTable(...args),
  fetchSettings: vi.fn().mockResolvedValue({
    redirect: { enabled: false, threshold: 10000, default_format: "json", ttl: 3600 },
    sampling: { default_sample_size: 1000 },
    cache: { default_ttl: 300 },
    naming: { domain_prefix: false, convention: "none" },
  }),
}));

function table(
  id: number,
  tableName: string,
  roleTtl: RoleTtl[],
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
    description: null,
    registeredAt: "2026-11-01T00:00:00+00:00",
    cacheTtl: 60,
    roleTtl,
    rootFields: { selectByPk: null, selectAggregate: null },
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
    productIds: [], // REQ-1634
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

const TABLES = [
  table(7, "orders", [], { region: "eu" }),
  table(8, "staging", [], { region: "eu", withdrawn: true }),
];
const SOURCES = [
  {
    id: "sales-pg",
    type: "postgresql",
    host: "localhost",
    port: 5432,
    database: "sales",
    username: "admin",
    dialect: "postgresql",
    cacheEnabled: true,
    cacheTtl: null,
    allowedDomains: [],
    namingConvention: null,
    path: null,
    description: "",
  },
];
const DOMAINS = [{ id: "sales", description: "Sales data" }];
const ROLES = [
  { id: "analyst", capabilities: [], domainAccess: ["*"] },
  { id: "trader", capabilities: [], domainAccess: ["*"] },
];
const ok = { success: true, message: "" };
const updateTable = vi.fn();
const updateTableNaming = vi.fn();
const updateTableCache = vi.fn();
const updateTableReplicate = vi.fn();
const updateTableLoadProtection = vi.fn();
const updateTableRoleTtl = vi.fn();

const calls: string[] = [];
const setTableRegion = vi.fn(async (id: number, region: string | null) => {
  calls.push(`region ${id} ${region}`);
  return ok;
});

vi.mock("../../hooks/useRegionQueries", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../hooks/useRegionQueries")>()),
  useRegionChoices: () => ({ regions: ["eu", "us"], connected: "eu" }),
  useSetTableRegion: () => setTableRegion,
}));

vi.mock("../../hooks/useAdminOpsQueries", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../hooks/useAdminOpsQueries")>()),
  usePurgeCacheByTable: () => ({ purgeCacheByTable: vi.fn(), loading: false }),
  useUpdateTableRoleTtl: () => ({ updateTableRoleTtl, loading: false }),
}));

vi.mock("../../hooks/useAdminQueries", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../hooks/useAdminQueries")>()),
  useTables: () => ({ tables: TABLES, loading: false, refetch: vi.fn() }),
  useTableDetails: () => ({ tables: TABLES, loading: false, refetch: vi.fn() }),
  useSources: () => ({ sources: SOURCES, loading: false, refetch: vi.fn() }),
  useDomains: () => ({ domains: DOMAINS, loading: false, refetch: vi.fn() }),
  useRoles: () => ({ roles: ROLES, loading: false, refetch: vi.fn() }),
  useDataProducts: () => ({ dataProducts: [], loading: false, refetch: vi.fn() }),
  useAllRelationships: () => ({ relationships: [], loading: false, refetch: vi.fn() }),
  useAvailableColumnsMetadataLazy: () => ({
    fetchColumns: async () => [],
    late: null,
    starting: false,
    startingTimedOut: false,
  }),
  useRefreshPolicyPreview: () => async () => null,
  useUpdateTable: () => ({ updateTable, loading: false }),
  useUpdateTableNaming: () => ({ updateTableNaming, loading: false }),
  useUpdateTableCache: () => ({ updateTableCache, loading: false }),
  useUpdateTableReplicate: () => ({ updateTableReplicate, loading: false }),
  useUpdateTableLoadProtection: () => ({ updateTableLoadProtection, loading: false }),
}));

import { TablesPage } from "../TablesPage";

describe("TablesPage — profiling acts as the roles the user acts as (REQ-1620)", () => {
  beforeEach(() => localStorage.clear());

  it("profiles under Role: All as the set, which the server serves as its meta-role", async () => {
    render(<TablesPage />);
    const list = await screen.findByTestId("tables-list");
    const row = (await within(list).findByText("orders")).closest("tr") as HTMLElement;
    await userEvent.click(row.querySelector("td:not(.list-select)") as HTMLElement);
    await userEvent.click(await screen.findByTestId("table-read-view-profile"));
    await waitFor(() => expect(profileTable).toHaveBeenCalledWith(7, "analyst,trader"));
  });
});

describe("TablesPage — a withdrawn table's preview acts as the roles the user acts as (REQ-1620, REQ-1921)", () => {
  beforeEach(() => localStorage.clear());

  it("previews a withdrawn table under Role: All as the set, asking for no single role", async () => {
    render(<TablesPage />);
    const list = await screen.findByTestId("tables-list");
    const row = (await within(list).findByText("staging")).closest("tr") as HTMLElement;
    await userEvent.click(row.querySelector("td:not(.list-select)") as HTMLElement);
    await userEvent.click(await screen.findByTestId("table-read-view-preview"));
    await waitFor(() =>
      expect(previewTable).toHaveBeenCalledWith(8, "analyst,trader", expect.anything()),
    );
    const pane = await screen.findByTestId("table-preview-modal");
    expect(await within(pane).findByText("41")).toBeInTheDocument();
    expect(within(pane).queryByText("No active role")).toBeNull();
  });
});
