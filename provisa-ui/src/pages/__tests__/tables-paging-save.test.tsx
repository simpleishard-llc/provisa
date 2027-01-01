// Copyright (c) 2026 Kenneth Stott
// Canary: 3ca68f49-0fc5-4cb7-a0e3-8290147e6d4c
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-318: the Paging section of the table edit form. A REST endpoint table sets its paging type
// and parameters; a connection table sets max rows, which may only lower the operator's bound.
// Saving persists the paging through updateTablePaging only when it changed; paging the table
// cannot take blocks the save before any mutation runs.

import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, waitFor, within } from "../../test-utils/render";
import userEvent from "@testing-library/user-event";
import type { RegisteredTable, RoleTtl } from "../../types/admin";
import { NO_PAGING } from "../tables/paging";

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
    role: "admin",
    selectedRoles: [{ id: "admin" }],
    actingRoles: "admin",
    // REQ-1944: the table editor's right -- without it the page is the governance-only view.
    capabilities: ["admin", "table_registration"],
    domainAccess: ["*"],
  }),
}));

vi.mock("../../components/admin/FilterInput", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../components/admin/FilterInput")>()),
  FilterInput: () => null,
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
  table(7, "pets", [], {
    pagingKind: "endpoint",
    pagination: { ...NO_PAGING, type: "offset", maxPages: 3 },
  }),
  table(8, "issues", [], { pagingKind: "connection", pagingCeilingRows: 1000 }),
  table(9, "orders", []),
  table(10, "events", [], { writeOps: ["insert"] }),
  table(11, "graph", [], { writeOps: [] }),
  table(12, "pet_by_id", [], {
    writeOps: [],
    columns: [
      {
        id: 120,
        columnName: "_nf_id",
        alias: null,
        computedSqlAlias: "_nf_id",
        description: null,
        visibleTo: [],
        masks: [],
        scope: null,
        // A remote GraphQL table's required argument: a query_param the registration records
        // as required (#204).
        nativeFilterType: "query_param",
        nativeFilterRequired: true,
      } as unknown as RegisteredTable["columns"][number],
    ],
  }),
  // A remote API's table: its source caches results, so it has a cache to drop.
  table(13, "remote_pets", [], { sourceId: "petstore-api" }),
];
const SOURCES = [
  {
    id: "petstore-api",
    type: "openapi",
    host: null,
    port: null,
    database: null,
    username: null,
    dialect: null,
    cacheEnabled: true,
    cacheTtl: null,
    allowedDomains: [],
    namingConvention: null,
    path: "https://petstore.example/openapi.json",
    description: "",
  },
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
const purgeCacheByTable = vi.fn(async () => ok);
const updateTableNaming = vi.fn();
const updateTableCache = vi.fn();
const updateTableReplicate = vi.fn();
const updateTableLoadProtection = vi.fn();
const updateTableRoleTtl = vi.fn();
const updateTablePaging = vi.fn();

vi.mock("../../hooks/useAdminOpsQueries", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../hooks/useAdminOpsQueries")>()),
  usePurgeCacheByTable: () => ({ purgeCacheByTable, loading: false }),
  useUpdateTableRoleTtl: () => ({ updateTableRoleTtl, loading: false }),
  useUpdateTablePaging: () => ({ updateTablePaging, loading: false }),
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

async function openEditor(name: string) {
  render(<TablesPage />);
  const row = (await screen.findByText(name)).closest("tr") as HTMLElement;
  await userEvent.click(row.querySelector("td:not(.list-select)") as HTMLElement);
  await userEvent.click(await screen.findByTestId("table-read-view-edit"));
  await userEvent.click(await screen.findByTestId("table-section-load"));
}

describe("TablesPage — Paging (REQ-318)", () => {
  beforeEach(() => {
    for (const fn of [
      updateTable,
      updateTableNaming,
      updateTableCache,
      updateTableReplicate,
      updateTableLoadProtection,
      updateTableRoleTtl,
      updateTablePaging,
    ]) {
      fn.mockReset();
      fn.mockResolvedValue(ok);
    }
  });

  it("shows no Paging section for a table nothing pages", async () => {
    await openEditor("orders");
    expect(screen.queryByTestId("paging-field")).not.toBeInTheDocument();
  });

  it("saves a REST endpoint's paging when it changed", async () => {
    await openEditor("pets");
    const field = await screen.findByTestId("paging-field");
    const maxPages = await within(field).findByRole("textbox", { name: "Max pages" });
    await userEvent.clear(maxPages);
    await userEvent.type(maxPages, "5");
    await userEvent.click(screen.getByTestId("table-edit-save"));
    // REQ-2109: the paging goes with the table's own save, in one transaction.
    await waitFor(() =>
      expect(updateTable).toHaveBeenCalledWith(
        expect.objectContaining({
          pagination: expect.objectContaining({ type: "offset", maxPages: 5 }),
        }),
      ),
    );
    expect(updateTablePaging).not.toHaveBeenCalled();
  });

  it("sends no paging when the paging is unchanged", async () => {
    await openEditor("pets");
    await userEvent.click(screen.getByTestId("table-edit-save"));
    await waitFor(() => expect(updateTable).toHaveBeenCalled());
    expect(updateTable.mock.calls[0][0]).not.toHaveProperty("pagination");
    expect(updateTablePaging).not.toHaveBeenCalled();
  });

  it("lets a connection table lower the operator's bound", async () => {
    await openEditor("issues");
    const rows = await screen.findByRole("textbox", { name: "Max rows per read" });
    expect(rows).toHaveAttribute("placeholder", "Default: 1000");
    await userEvent.type(rows, "200");
    await userEvent.click(screen.getByTestId("table-edit-save"));
    await waitFor(() =>
      expect(updateTable).toHaveBeenCalledWith(
        expect.objectContaining({ pagination: expect.objectContaining({ maxRows: 200 }) }),
      ),
    );
  });

  it("blocks the save when a connection table would raise the operator's bound", async () => {
    await openEditor("issues");
    await userEvent.type(await screen.findByRole("textbox", { name: "Max rows per read" }), "5000");
    expect(
      await screen.findByText(
        "At most 1000: a table may lower the operator's bound, never raise it.",
      ),
    ).toBeInTheDocument();
    await userEvent.click(screen.getByTestId("table-edit-save"));
    expect(await screen.findByText("Fix the paging errors before saving.")).toBeInTheDocument();
    expect(updateTable).not.toHaveBeenCalled();
    expect(updateTablePaging).not.toHaveBeenCalled();
  });

  it("reports a server refusal in the reader's language", async () => {
    updateTable.mockResolvedValue({
      success: false,
      message: "table 'issues': max_rows=900 is above graphql_remote.max_rows=800",
      code: "schema.paging_above_ceiling",
      params: { table: "issues", max_rows: 900, ceiling: 800 },
    });
    await openEditor("issues");
    await userEvent.type(await screen.findByRole("textbox", { name: "Max rows per read" }), "900");
    await userEvent.click(screen.getByTestId("table-edit-save"));
    expect(
      await screen.findByText(
        "Table issues: max_rows=900 is above graphql_remote.max_rows=800; a table may lower the operator's bound, never raise it.",
      ),
    ).toBeInTheDocument();
  });
});

describe("TablesPage — the writes a table takes", () => {
  // The writes are read on the table's Query section.
  async function openTable(name: string): Promise<void> {
    render(<TablesPage />);
    const row = (await screen.findByText(name)).closest("tr") as HTMLElement;
    await userEvent.click(row.querySelector("td:not(.list-select)") as HTMLElement);
    await userEvent.click(await screen.findByTestId("table-section-query"));
  }

  it("names every write its source takes for a writable table", async () => {
    await openTable("orders");
    expect(await screen.findByTestId("table-read-view-writable")).toHaveTextContent(
      "DELETE, INSERT, UPDATE",
    );
  });

  it("names only inserts for an append-only source", async () => {
    await openTable("events");
    const writes = await screen.findByTestId("table-read-view-writable");
    expect(writes).toHaveTextContent("INSERT");
    expect(writes).not.toHaveTextContent("UPDATE");
  });

  it("says No writes for a table whose source takes no writes", async () => {
    await openTable("graph");
    expect(await screen.findByTestId("table-read-view-writable")).toHaveTextContent("No writes");
  });
});

describe("TablesPage — a table that needs a required filter", () => {
  async function openTable(name: string): Promise<void> {
    render(<TablesPage />);
    const row = (await screen.findByText(name)).closest("tr") as HTMLElement;
    await userEvent.click(row.querySelector("td:not(.list-select)") as HTMLElement);
  }

  // #204: both stay, and each asks for the required value before anything is read.
  it("asks for the required value before it profiles", async () => {
    await openTable("pet_by_id");
    await userEvent.click(await screen.findByTestId("table-read-view-profile"));
    expect(await screen.findByTestId("native-params-modal")).toBeInTheDocument();
    expect(screen.getByTestId("native-param-_nf_id")).toBeRequired();
    expect(screen.getByTestId("native-params-run-btn")).toBeDisabled();
  });

  it("asks for the required value before it previews", async () => {
    await openTable("pet_by_id");
    await userEvent.click(await screen.findByTestId("table-read-view-preview"));
    expect(await screen.findByTestId("table-preview-params-hint")).toBeInTheDocument();
    expect(screen.getByTestId("preview-param-_nf_id")).toBeRequired();
    expect(screen.getByTestId("preview-run-btn")).toBeDisabled();
  });

  it("offers preview and profile for a table with no required filter", async () => {
    await openTable("orders");
    expect(await screen.findByTestId("table-read-view-preview")).toBeInTheDocument();
    expect(screen.getByTestId("table-read-view-profile")).toBeInTheDocument();
  });
});

describe("TablesPage — Invalidate Cache is the panel's, not the list's", () => {
  async function openTable(name: string): Promise<void> {
    render(<TablesPage />);
    const row = (await screen.findByText(name)).closest("tr") as HTMLElement;
    await userEvent.click(row.querySelector("td:not(.list-select)") as HTMLElement);
  }

  it("offers it as an action in the panel's head for a table whose source caches results", async () => {
    await openTable("remote_pets");
    expect(screen.queryByRole("button", { name: "Invalidate Cache", hidden: true })).toBe(
      screen.getByTestId("table-read-view-invalidate-cache"),
    );
    const head = screen.getByTestId("tables-split-panel").querySelector(".split-pane__head")!;
    expect(head).toContainElement(screen.getByTestId("table-read-view-invalidate-cache"));
    await userEvent.click(screen.getByTestId("table-read-view-invalidate-cache"));
    expect(purgeCacheByTable).toHaveBeenCalledWith(13);
  });

  it("offers it nowhere for a table whose source caches nothing, and never in a list row", async () => {
    await openTable("orders");
    await screen.findByTestId("table-read-view-preview");
    expect(screen.queryByTestId("table-read-view-invalidate-cache")).toBeNull();
    expect(within(screen.getByTestId("tables-list")).queryByText("Invalidate Cache")).toBeNull();
  });
});
