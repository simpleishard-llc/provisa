// Copyright (c) 2026 Kenneth Stott
// Canary: 9b2f6d41-3c8e-4a57-b0d2-7e1f5a9c3d86
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2199: + Model on the Tables page is a split button. The button opens the entity/fact form;
// its drop down reads Entity/Fact, Star Schema and Data Vault, and each opens in the + Model panel:
// the entity/fact form as it is, or that method's wizard at its first question, its step choices
// the panel's command bar and its Close behind the panel's unsaved-changes guard (REQ-2199,
// amended 2026-11-27).

import { describe, it, expect, vi, beforeEach } from "vitest";
import userEvent from "@testing-library/user-event";
import { renderWithProviders, screen, waitFor } from "../../test-utils/render";
import i18n from "../../i18n";
import type { RegisteredTable, RoleTtl } from "../../types/admin";

const t = i18n.getFixedT("en");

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

vi.mock("../../api/admin", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../api/admin")>()),
  profileTable: (...args: unknown[]) => profileTable(...args),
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
  table(8, "staging", [], { region: "eu" }),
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

async function openMenu() {
  renderWithProviders(<TablesPage />, { initialEntries: ["/tables"] });
  await userEvent.click(await screen.findByTestId("tables-model-menu"));
}

describe("TablesPage — + Model's drop down", () => {
  beforeEach(() => localStorage.clear());

  it("reads Entity/Fact, Star Schema and Data Vault", async () => {
    await openMenu();
    expect(await screen.findByTestId("tables-model-entity-fact")).toHaveTextContent(
      t("tablesPage.modelEntityFact"),
    );
    expect(screen.getByTestId("tables-model-star")).toHaveTextContent(
      t("tablesPage.modelStarSchema"),
    );
    expect(screen.getByTestId("tables-model-vault")).toHaveTextContent(
      t("tablesPage.modelDataVault"),
    );
  });

  it("Entity/Fact opens the entity/fact form as it is", async () => {
    await openMenu();
    await userEvent.click(await screen.findByTestId("tables-model-entity-fact"));
    expect(await screen.findByTestId("modeling-kind")).toBeInTheDocument();
  });

  it("the button itself opens the entity/fact form", async () => {
    renderWithProviders(<TablesPage />, { initialEntries: ["/tables"] });
    await userEvent.click(await screen.findByTestId("tables-model-toggle"));
    expect(await screen.findByTestId("modeling-kind")).toBeInTheDocument();
  });

  it("Star Schema opens its wizard at the business process, in the panel", async () => {
    await openMenu();
    await userEvent.click(await screen.findByTestId("tables-model-star"));
    expect(await screen.findByTestId("wizard-step-process")).toBeInTheDocument();
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(screen.getByTestId("tables-split-panel")).toContainElement(
      screen.getByTestId("wizard-step-process"),
    );
    expect(screen.getByTestId("tables-split-title")).toHaveTextContent(
      t("tablesPage.panelStarSchema"),
    );
    expect(screen.queryByTestId("modeling-kind")).toBeNull();
  });

  it("Data Vault opens its wizard at the hubs, in the panel, its choices in the panel's head", async () => {
    await openMenu();
    await userEvent.click(await screen.findByTestId("tables-model-vault"));
    expect(await screen.findByTestId("wizard-step-hubs")).toBeInTheDocument();
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(screen.getByTestId("tables-split-title")).toHaveTextContent(
      t("tablesPage.panelDataVault"),
    );
    const head = screen.getByTestId("tables-split-actions");
    await waitFor(() => expect(head).toContainElement(screen.getByTestId("wizard-next")));
    expect(head).toContainElement(screen.getByTestId("wizard-close"));
    // Untouched, Close leaves at once.
    await userEvent.click(screen.getByTestId("wizard-close"));
    await waitFor(() => expect(screen.queryByTestId("wizard-step-hubs")).toBeNull());
  });

  it("Close on a wizard with answers asks before discarding them", async () => {
    await openMenu();
    await userEvent.click(await screen.findByTestId("tables-model-vault"));
    await userEvent.click(await screen.findByTestId("vault-hub-add"));
    await userEvent.type(screen.getByTestId("vault-hub-concept-0"), "Customer");
    await userEvent.click(await screen.findByTestId("wizard-close"));
    await userEvent.click(await screen.findByTestId("discard-changes-confirm"));
    await waitFor(() => expect(screen.queryByTestId("wizard-step-hubs")).toBeNull());
  });
});
