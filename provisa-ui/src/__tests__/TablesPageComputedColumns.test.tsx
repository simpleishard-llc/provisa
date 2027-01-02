// Copyright (c) 2026 Kenneth Stott
// Canary: ba0aa8ee-d55a-40bd-9915-d576c2e64fe6
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2378: a table's computed columns on its page's Columns section. The read view lists them
// beside the table's own columns, marked computed with their expression; the editor adds, edits
// and removes them, and Save sends them through updateTable, whose refusal is shown by name.

import { describe, it, expect, vi, beforeEach } from "vitest";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { render } from "../test-utils/render";
import { editorOf, typeInto } from "../test-utils/codeEditor";
import type { RegisteredTable, TableColumn } from "../types/admin";

const updateTable = vi.hoisted(() => vi.fn());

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
  fetchIrTypes: vi.fn().mockResolvedValue(["varchar"]),
}));

function column(id: number, name: string): TableColumn {
  return {
    id,
    columnName: name,
    visibleTo: [],
    masks: [],
    alias: null,
    computedSqlAlias: name,
    computedGqlAlias: name,
    description: null,
    dataType: "varchar",
    nativeFilterType: null,
    isPrimaryKey: false,
    isForeignKey: false,
    isAlternateKey: false,
    scope: "domain",
    isImplicitMeasure: false,
    isImplicitDimension: false,
  };
}

const FULL_NAME = {
  name: "full_name",
  expression: "first_name || ' ' || last_name",
  dataType: "varchar",
  piiTerm: null,
};

function people(overrides: Partial<RegisteredTable> = {}): RegisteredTable {
  const serving = "cache" as const;
  return {
    id: 31,
    version: 1,
    sourceId: "sales-pg",
    domainId: "sales",
    schemaName: "public",
    tableName: "people",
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
    columns: [column(1, "first_name"), column(2, "last_name")],
    writeGrants: [],
    uniqueConstraints: [],
    computedColumns: [FULL_NAME],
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

const REFETCH = vi.fn().mockResolvedValue({ data: undefined });
const NONE: never[] = [];
const TABLES = { tables: [people()], loading: false, refetch: REFETCH };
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
const TAGS = [
  {
    id: "pii",
    description: "Personal data",
    appliesTo: ["column"],
    isSystem: true,
    derived: false,
    reasonPolicy: "optional",
    expiresPolicy: "optional",
    paramPolicy: "none",
    copyToDerived: "never",
    sensitive: false,
    paramValues: [],
    requiresCitation: false,
    required: false,
    allowedDomains: [],
    citations: [],
  },
];
const DOMAINS = { domains: [{ id: "sales", description: "" }], loading: false, refetch: REFETCH };

vi.mock("../hooks/useRegionQueries", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../hooks/useRegionQueries")>()),
  useRegionChoices: () => ({ regions: [], connected: null }),
  useSetTableRegion: () => vi.fn(),
}));
vi.mock("../hooks/useTagQueries", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../hooks/useTagQueries")>()),
  useTags: () => ({ tags: TAGS, loading: false, refetch: REFETCH }),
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
  useRegisterTable: () => ({ registerTable: vi.fn(), loading: false }),
  useUpdateTable: () => ({ updateTable, loading: false }),
  useUpdateTableNaming: () => ({ updateTableNaming: vi.fn(), loading: false }),
  useUpdateTableCache: () => ({ updateTableCache: vi.fn(), loading: false }),
  useUpdateTableReplicate: () => ({ updateTableReplicate: vi.fn(), loading: false }),
  useUpdateTableLoadProtection: () => ({ updateTableLoadProtection: vi.fn(), loading: false }),
}));

import { TablesPage } from "../pages/TablesPage";

const COLUMNS_URL = "/tables?table=31&section=columns";

/** Opens the table's editor on its Columns section. */
async function openEditor() {
  render(<TablesPage />, { initialEntries: [COLUMNS_URL] });
  await userEvent.click(await screen.findByTestId("table-read-view-edit"));
  await screen.findByTestId("table-edit-save");
}

beforeEach(() => {
  updateTable.mockReset();
  TABLES.tables = [people()];
});

describe("a table's computed columns on its Columns section (REQ-2378)", () => {
  it("are listed beside its own columns, marked computed, with their expression", async () => {
    render(<TablesPage />, { initialEntries: [COLUMNS_URL] });
    const row = await screen.findByTestId("computed-column-full_name");
    expect(screen.getByTestId("table-read-column-first_name")).toBeInTheDocument();
    expect(within(row).getByText("full_name")).toBeInTheDocument();
    expect(within(row).getByTestId("computed-badge")).toHaveTextContent(/computed/i);
    expect(within(row).getByText(FULL_NAME.expression)).toBeInTheDocument();
  });

  it("are tagged on its page as its own columns are", async () => {
    render(<TablesPage />, { initialEntries: [COLUMNS_URL] });
    const row = await screen.findByTestId("computed-column-full_name");
    const own = screen.getByTestId("table-read-column-first_name");
    expect(within(own).getByTestId("tag-picker-toggle")).toBeInTheDocument();
    expect(within(row).getByTestId("tag-picker-toggle")).toBeInTheDocument();
  });

  it("show pii carried through their term, as its own columns do", async () => {
    TABLES.tables = [people({ computedColumns: [{ ...FULL_NAME, piiTerm: "Person name" }] })];
    render(<TablesPage />, { initialEntries: [COLUMNS_URL] });
    const row = await screen.findByTestId("computed-column-full_name");
    expect(within(row).getByTestId("tag-pill-pii")).toBeInTheDocument();
    const own = screen.getByTestId("table-read-column-first_name");
    expect(within(own).queryByTestId("tag-pill-pii")).toBeNull();
  });

  it("show the type derived from their expression under Type and keys", async () => {
    render(<TablesPage />, { initialEntries: [COLUMNS_URL] });
    await screen.findByTestId("computed-column-full_name");
    expect(screen.queryByTestId("computed-column-type-full_name")).toBeNull();
    await userEvent.click(screen.getByRole("tab", { name: "Type and keys" }));
    expect(await screen.findByTestId("computed-column-type-full_name")).toHaveTextContent(
      "text", // as the page names a varchar, a stored column's too
    );
  });

  it("are listed in the editor too", async () => {
    await openEditor();
    const row = await screen.findByTestId("computed-column-full_name");
    expect(within(row).getByTestId("computed-badge")).toBeInTheDocument();
    expect(within(row).getByText(FULL_NAME.expression)).toBeInTheDocument();
  });

  it("saves one added in the editor through updateTable", async () => {
    TABLES.tables = [people({ computedColumns: [] })];
    updateTable.mockResolvedValue({ success: true, message: "" });
    await openEditor();
    await userEvent.click(screen.getByTestId("computed-column-add"));
    await userEvent.type(await screen.findByTestId("computed-column-name"), "full_name");
    typeInto(editorOf("computed-column-expression"), FULL_NAME.expression);
    await userEvent.click(screen.getByTestId("computed-column-apply"));
    expect(await screen.findByTestId("computed-column-full_name")).toBeInTheDocument();
    await userEvent.click(screen.getByTestId("table-edit-save"));
    await waitFor(() => expect(updateTable).toHaveBeenCalledTimes(1));
    expect(updateTable.mock.calls[0][0]).toMatchObject({
      computedColumns: [{ name: FULL_NAME.name, expression: FULL_NAME.expression }],
    });
  });

  it("edits and removes one, and Save sends what is left", async () => {
    const initials = {
      name: "initials",
      expression: "left(first_name, 1)",
      dataType: "text",
      piiTerm: null,
    };
    TABLES.tables = [people({ computedColumns: [FULL_NAME, initials] })];
    updateTable.mockResolvedValue({ success: true, message: "" });
    await openEditor();
    await userEvent.click(await screen.findByTestId("computed-column-edit-full_name"));
    typeInto(editorOf("computed-column-expression"), "last_name || ', ' || first_name");
    await userEvent.click(screen.getByTestId("computed-column-apply"));
    await userEvent.click(screen.getByTestId("computed-column-remove-initials"));
    expect(screen.queryByTestId("computed-column-initials")).toBeNull();
    await userEvent.click(screen.getByTestId("table-edit-save"));
    await waitFor(() => expect(updateTable).toHaveBeenCalledTimes(1));
    expect(updateTable.mock.calls[0][0].computedColumns).toEqual([
      { name: "full_name", expression: "last_name || ', ' || first_name" },
    ]);
  });

  it("shows a refused save's message by name", async () => {
    const refusal =
      "table 'people': computed column 'total' references another table, orders: orders.total";
    updateTable.mockResolvedValue({ success: false, message: refusal });
    await openEditor();
    await userEvent.click(screen.getByTestId("table-edit-save"));
    expect(await screen.findByTestId("form-problem")).toHaveTextContent(refusal);
  });
});

// REQ-2367 (amended 2026-12-24): a refused Save opens the page of the column it names.
describe("a table's save refused over a column on another page", () => {
  it.each([
    ["column", { column: "c_120" }],
    ["columns", { columns: "c_120, c_130" }],
  ])("opens that column's page, named by %s", async (_name, params) => {
    TABLES.tables = [
      people({
        columns: Array.from({ length: 150 }, (_, i) => column(i + 1, `c_${i}`)),
        computedColumns: [],
      }),
    ];
    updateTable.mockResolvedValue({ success: false, message: "refused", params });
    await openEditor();
    expect(await screen.findByTestId("column-row-c_0")).toBeInTheDocument();
    expect(screen.queryByTestId("column-row-c_120")).toBeNull();
    await userEvent.click(screen.getByTestId("table-edit-save"));
    expect(await screen.findByTestId("column-row-c_120")).toBeInTheDocument();
    expect(screen.queryByTestId("column-row-c_0")).toBeNull();
  });
});
