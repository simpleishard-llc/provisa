// Copyright (c) 2026 Kenneth Stott
// Canary: b5cb4f89-2ac0-4386-abcf-930b5e6a4d6f
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// A view handed over from the SQL editor is created on the Tables/Views page: Save registers it,
// reloads the list, and selects the new view's row.

import { describe, it, expect, vi } from "vitest";
import { fireEvent, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useLocation } from "react-router-dom";
import { render } from "../test-utils/render";
import type { RegisteredTable } from "../types/admin";
import type { Registration } from "../pages/tables/draftTable";

const registerTable = vi.hoisted(() => vi.fn());

// One Set for every render, as the provider's state is: a new one each render re-runs every
// effect that depends on it, and one whose answer re-renders the page then runs without end.
const checkedDomains = vi.hoisted(() => new Set<string>());
vi.mock("../context/DomainFilterContext", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../context/DomainFilterContext")>()),
  useDomainFilter: () => ({
    checkedDomains,
    domains: [],
    domainsEnabled: true,
    setDomains: vi.fn(),
    selectedDomain: null,
    setSelectedDomain: vi.fn(),
    toggleDomain: vi.fn(),
    ensureDomainChecked: vi.fn(),
  }),
}));
vi.mock("../context/AuthContext", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../context/AuthContext")>()),
  useAuth: () => ({
    role: "admin",
    selectedRoles: ["admin"],
    capabilities: ["admin", "table_registration"],
    domainAccess: ["*"],
  }),
}));
vi.mock("../api/admin", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api/admin")>()),
  fetchSettings: vi.fn().mockResolvedValue({
    redirect: { enabled: false, threshold: 10000, default_format: "json", ttl: 3600 },
    sampling: { default_sample_size: 1000 },
    cache: { default_ttl: 300 },
    naming: { domain_prefix: false, convention: "none" },
  }),
}));

function view(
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
    description: null,
    registeredAt: "2026-11-01T00:00:00+00:00",
    cacheTtl: 60,
    roleTtl: [],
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

const REFETCH = vi.fn().mockResolvedValue(undefined);
const NONE: never[] = [];
const TABLES = {
  tables: [
    view(7, "eod_totals", {
      sourceId: "sales-pg",
      domainId: "sales",
      schemaName: "views",
      viewSql: "SELECT 1 AS total",
    }),
  ],
  loading: false,
  refetch: REFETCH,
};
const SOURCES = [
  {
    id: "sales-pg",
    type: "postgresql",
    host: "localhost",
    port: 5432,
    database: "sales",
    username: "u",
    dialect: "postgresql",
    cacheEnabled: true,
    cacheTtl: null,
    allowedDomains: [],
    namingConvention: null,
    path: null,
    description: "",
  },
];
const DOMAINS = {
  domains: [{ id: "sales", description: "" }],
  loading: false,
  refetch: REFETCH,
};

vi.mock("../hooks/useRegionQueries", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../hooks/useRegionQueries")>()),
  useRegionChoices: () => ({ regions: [], connected: null }),
  useSetTableRegion: () => vi.fn(),
}));
vi.mock("../hooks/useAdminOpsQueries", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../hooks/useAdminOpsQueries")>()),
  usePurgeCacheByTable: () => ({ purgeCacheByTable: vi.fn(), loading: false }),
  useUpdateTableRoleTtl: () => ({ updateTableRoleTtl: vi.fn(), loading: false }),
}));
vi.mock("../hooks/useAdminQueries", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../hooks/useAdminQueries")>()),
  useTables: () => TABLES,
  useTableDetails: () => TABLES,
  useSources: () => ({ sources: SOURCES, loading: false, refetch: REFETCH }),
  useDomains: () => DOMAINS,
  useRoles: () => ({ roles: NONE, loading: false, refetch: REFETCH }),
  useDataProducts: () => ({ dataProducts: NONE, loading: false, refetch: REFETCH }),
  useAllRelationships: () => ({ relationships: NONE, loading: false, refetch: REFETCH }),
  useAvailableColumnsMetadataLazy: () => ({
    fetchColumns: async () => [],
    late: null,
    starting: false,
    startingTimedOut: false,
  }),
  useRefreshPolicyPreview: () => async () => null,
  useRegisterTable: () => ({ registerTable, loading: false }),
  useUpdateTable: () => ({ updateTable: vi.fn(), loading: false }),
  useUpdateTableNaming: () => ({ updateTableNaming: vi.fn(), loading: false }),
  useUpdateTableCache: () => ({ updateTableCache: vi.fn(), loading: false }),
  useUpdateTableReplicate: () => ({ updateTableReplicate: vi.fn(), loading: false }),
  useUpdateTableLoadProtection: () => ({ updateTableLoadProtection: vi.fn(), loading: false }),
}));

import { TablesPage } from "../pages/TablesPage";

const REGISTRATION: Registration = {
  input: {
    sourceId: "sales-pg",
    domainId: "sales",
    schemaName: "views",
    tableName: "eod_totals",
    viewSql: "SELECT 1 AS total",
    columns: [{ name: "total", dataType: "integer", visibleTo: ["admin"] }],
  },
  pagination: null,
  pagingKind: null,
  pagingCeilingRows: null,
  rowRules: [],
};

describe("the Tables list's search", () => {
  it("lists the tables matching every word of the search, or either side of or", async () => {
    const before = TABLES.tables;
    TABLES.tables = ["orders", "customers", "invoices"].map((name, i) =>
      view(20 + i, name, {
        sourceId: "sales-pg",
        domainId: "sales",
        schemaName: "public",
        viewSql: null,
      }),
    );
    try {
      render(<TablesPage />, { initialEntries: ["/tables"] });
      await waitFor(() =>
        expect(document.querySelector('[data-table-row="sales-pg.customers"]')).not.toBeNull(),
      );
      fireEvent.change(screen.getByTestId("filter-input"), {
        target: { value: "orders or invoices" },
      });
      await waitFor(() =>
        expect(document.querySelector('[data-table-row="sales-pg.customers"]')).toBeNull(),
      );
      expect(document.querySelector('[data-table-row="sales-pg.orders"]')).not.toBeNull();
      expect(document.querySelector('[data-table-row="sales-pg.invoices"]')).not.toBeNull();
      // Every word is required, and a word with a leading - must not be found.
      fireEvent.change(screen.getByTestId("filter-input"), {
        target: { value: "sales -invoices" },
      });
      await waitFor(() =>
        expect(document.querySelector('[data-table-row="sales-pg.invoices"]')).toBeNull(),
      );
      expect(document.querySelector('[data-table-row="sales-pg.orders"]')).not.toBeNull();
      expect(document.querySelector('[data-table-row="sales-pg.customers"]')).not.toBeNull();
    } finally {
      TABLES.tables = before;
    }
  });
});

describe("a view handed over from the SQL editor", () => {
  it("is selected in the list once Save registers it", async () => {
    registerTable.mockResolvedValue({
      success: true,
      message: "",
      code: "schema.table_registered",
      params: { table: "eod_totals", id: 7 },
    });
    render(<TablesPage />, {
      initialEntries: [{ pathname: "/views", state: { createView: REGISTRATION } }],
    });
    await userEvent.click(await screen.findByTestId("table-edit-save"));
    await waitFor(() => expect(registerTable).toHaveBeenCalledTimes(1));
    await waitFor(() => {
      const row = document.querySelector('[data-table-row="sales-pg.eod_totals"]');
      expect(row).not.toBeNull();
      expect(row).toHaveAttribute("aria-selected", "true");
    });
  });
});

function Here() {
  return <div data-testid="here">{useLocation().search}</div>;
}

describe("?open=<source>.<table> (REQ-2277 rule 4)", () => {
  it("is replaced by ?table=<id>, keeping the other parameters", async () => {
    const before = TABLES.tables;
    TABLES.tables = [
      view(31, "orders", { sourceId: "sales-pg", domainId: "sales", schemaName: "public" }),
    ];
    try {
      render(
        <>
          <TablesPage />
          <Here />
        </>,
        { initialEntries: ["/tables?open=sales-pg.orders&section=columns"] },
      );
      await waitFor(() => {
        const params = new URLSearchParams(screen.getByTestId("here").textContent ?? "");
        expect(params.get("table")).toBe("31");
        expect(params.has("open")).toBe(false);
        expect(params.get("section")).toBe("columns");
      });
    } finally {
      TABLES.tables = before;
    }
  });
});
