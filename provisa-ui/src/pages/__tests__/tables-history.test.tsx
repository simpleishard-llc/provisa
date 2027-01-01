// Copyright (c) 2026 Kenneth Stott
// Canary: 45809fec-ad93-4d01-99e1-2cac264c2201
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2109: a table or view that keeps history is badged HISTORY in the Tables and Views lists,
// beside DIMENSION and FACT, and its detail says so with the way to query it as of or as recorded.

import { describe, it, expect, vi, beforeEach } from "vitest";
import { fireEvent, render, screen, waitFor, within } from "../../test-utils/render";
import userEvent from "@testing-library/user-event";
import type { RegisteredTable, RoleTtl } from "../../types/admin";
import i18n from "../../i18n";
import { getStored } from "../../lib/browserStorage";

const navigateTo = vi.fn();
vi.mock("react-router-dom", async (importOriginal) => ({
  ...(await importOriginal<typeof import("react-router-dom")>()),
  useNavigate: () => navigateTo,
}));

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
    selectedRoles: [{ id: "admin", effectiveCapabilities: [], effectiveResidencyValues: [] }],
    // REQ-1944: the table editor's right -- without it the page is the governance-only view.
    capabilities: ["admin", "table_registration", "create_view"],
    domainAccess: ["*"],
  }),
}));

vi.mock("../../components/admin/FilterInput", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../components/admin/FilterInput")>()),
  FilterInput: (props: { value: string; onChange: (value: string) => void }) => (
    <input
      data-testid="filter-input"
      value={props.value}
      onChange={(e) => props.onChange(e.target.value)}
    />
  ),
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

let TABLES = [table(7, "orders", [], { region: "eu" }), table(8, "staging", [], { region: "eu" })];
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
// REQ-2153: what another domain lists, names only.
const LISTED = [
  { domainId: "hr", tableName: "staff", columnNames: ["id", "title"] },
  { domainId: "hr", tableName: "payroll", columnNames: ["id"] },
  { domainId: "ops2", tableName: "jobs", columnNames: ["id"] },
];
const ok = { success: true, message: "" };
const refetchTables = vi.fn();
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
  useTables: () => ({ tables: TABLES, loading: false, refetch: refetchTables }),
  useTableDetails: () => ({ tables: TABLES, loading: false, refetch: refetchTables }),
  useSources: () => ({ sources: SOURCES, loading: false, refetch: async () => ({}) }),
  useDomains: () => ({ domains: DOMAINS, loading: false, refetch: async () => ({}) }),
  useRoles: () => ({ roles: ROLES, loading: false, refetch: async () => ({}) }),
  useDataProducts: () => ({ dataProducts: [], loading: false, refetch: async () => ({}) }),
  useListedNames: () => LISTED,
  useAllRelationships: () => ({ relationships: [], loading: false, refetch: async () => ({}) }),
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

// REQ-2180 (amended 2026-11-24): the suggestion counts the caller receives, and one table's
// suggestions.
const suggestionCounts = vi.fn();
const tableSuggestions = vi.fn();
vi.mock("../../api/productSuggestions", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../api/productSuggestions")>()),
  suggestionCounts: () => suggestionCounts(),
  tableSuggestions: (domainId: string, tableName: string) => tableSuggestions(domainId, tableName),
}));

// The form that creates or redefines a view, as the page sees it: it reports the view it made.
vi.mock("../tables/ViewDefinitionForm", () => ({
  ViewDefinitionForm: (props: {
    editing: RegisteredTable | null;
    onSuccess: (created?: string) => void;
  }) => (
    <div data-testid="view-form-stub">
      {props.editing ? `redefining ${props.editing.tableName}` : "a new view"}
      <button onClick={() => props.onSuccess(props.editing ? undefined : "rev_by_region")}>
        saved
      </button>
    </div>
  ),
}));

// The short register step, as the page sees it: it reports the table it registered, by the id the
// server gave it.
vi.mock("../tables/RegisterTableForm", () => ({
  RegisterTableForm: (props: { onSuccess: (registered: { id: number } | null) => void }) => (
    <button onClick={() => props.onSuccess({ id: 10 })}>registered</button>
  ),
}));

import { TablesPage } from "../TablesPage";

const t = i18n.getFixedT("en");
const HISTORY = {
  businessKey: ["trade_id"],
  validTime: "trade_date",
  recordedTime: "updated_at",
};

beforeEach(() => {
  navigateTo.mockReset();
  suggestionCounts.mockReset().mockResolvedValue([]);
  tableSuggestions.mockReset().mockResolvedValue([]);
  TABLES = [
    table(7, "trades", [], HISTORY),
    table(8, "orders", [], { modelingRole: "dimension" }),
    table(9, "trade_log", [], {
      schemaName: "views",
      viewSql: "SELECT 1",
      materialize: true,
      ...HISTORY,
    }),
  ];
  refetchTables.mockReset().mockImplementation(async () => ({ data: { tables: TABLES } }));
});

describe("HISTORY badge", () => {
  it("a bitemporal table has it, with its tooltip, beside DIMENSION; another has none", async () => {
    render(<TablesPage />);
    const list = await screen.findByTestId("tables-list");
    const badge = within(list).getByTestId("tables-history-trades");
    expect(badge).toHaveTextContent(t("tablesPage.history.badge"));
    expect(badge).toHaveAttribute("title", t("tablesPage.history.title"));
    expect(t("tablesPage.history.title")).toBe(
      "Keeps history: query it as of or as recorded (Time Travel)",
    );
    expect(within(list).getByTestId("tables-modeling-role-orders")).toBeInTheDocument();
    expect(within(list).queryByTestId("tables-history-orders")).toBeNull();
  });

  it("a bitemporal view has it in the Views list", async () => {
    render(<TablesPage viewsOnly />);
    const list = await screen.findByTestId("tables-list");
    expect(within(list).getByTestId("tables-history-trade_log")).toBeInTheDocument();
  });
});

// REQ-1361 (amended 2026-12-13): the badge is the role + Model recorded; nothing implies one.
describe("Fact and Dimension badges", () => {
  it("shows none on a table with aggregates and group-by on and no recorded role", async () => {
    TABLES = [table(8, "orders", [], { enableAggregates: true, enableGroupBy: true })];
    render(<TablesPage />);
    const list = await screen.findByTestId("tables-list");
    expect(await within(list).findByText("orders")).toBeInTheDocument();
    expect(within(list).queryByText(t("tablesPage.modelingRole.fact"))).toBeNull();
    expect(within(list).queryByText(t("tablesPage.modelingRole.dimension"))).toBeNull();
  });

  it("shows each its own on a fact and a dimension made with + Model", async () => {
    // As + Model registers them: a materialized view with its role, and aggregates on by default.
    const modeled = { viewSql: "SELECT 1", materialize: true, enableAggregates: true };
    TABLES = [
      table(11, "order_facts", [], { ...modeled, modelingRole: "fact" }),
      table(12, "customer", [], { ...modeled, modelingRole: "dimension", enableGroupBy: true }),
    ];
    render(<TablesPage />);
    const list = await screen.findByTestId("tables-list");
    expect(within(list).getByTestId("tables-modeling-role-order_facts")).toHaveTextContent(
      t("tablesPage.modelingRole.fact"),
    );
    expect(within(list).getByTestId("tables-modeling-role-customer")).toHaveTextContent(
      t("tablesPage.modelingRole.dimension"),
    );
    expect(within(list).getAllByText(t("tablesPage.modelingRole.fact"))).toHaveLength(1);
    expect(within(list).getAllByText(t("tablesPage.modelingRole.dimension"))).toHaveLength(1);
  });
});

// REQ-1443 (amended 2026-12-23): the views Provisa generates for a domain say so, and can be left out.
describe("the views Provisa generates", () => {
  const view = { viewSql: "SELECT 1", materialize: true };
  const names = (list: HTMLElement) =>
    ["party", "crm_entity_links", "crm_library_documents", "x_entity_links"].filter(
      (name) => within(list).queryByText(name) !== null,
    );
  const choose = async (name: string) => {
    await userEvent.click(screen.getByTestId("tables-tag-filter"));
    await userEvent.click(await screen.findByRole("menuitem", { name, hidden: true }));
  };

  beforeEach(() => {
    TABLES = [
      table(20, "party", [], { ...view, modelingRole: "dimension", derivedTags: ["dimension"] }),
      table(21, "crm_entity_links", [], { ...view, derivedTags: ["entity_links"] }),
      table(22, "crm_library_documents", [], { ...view, derivedTags: ["library"] }),
      table(23, "x_entity_links", [], view),
    ];
  });

  it.each([true, false])("are badged by their tag, never by a name (Views: %s)", async (views) => {
    render(<TablesPage viewsOnly={views} />);
    const list = await screen.findByTestId("tables-list");
    const links = await within(list).findByTestId("tables-derived-tag-crm_entity_links");
    expect(links).toHaveTextContent(t("tablesPage.tagName.entity_links"));
    expect(links).toHaveAttribute("title", t("tablesPage.generatedTitle.entity_links"));
    expect(within(list).getByTestId("tables-derived-tag-crm_library_documents")).toHaveTextContent(
      t("tablesPage.tagName.library"),
    );
    expect(within(list).queryByTestId("tables-derived-tag-x_entity_links")).toBeNull();
    // A modeling role is badged once, as before.
    expect(within(list).queryByTestId("tables-derived-tag-party")).toBeNull();
  });

  it("are left out by the menu's text in the box, or are all it lists", async () => {
    render(<TablesPage viewsOnly />);
    const list = await screen.findByTestId("tables-list");
    const box = screen.getByTestId("filter-input");
    expect(names(list)).toHaveLength(4);
    await choose("Not generated");
    expect(box).toHaveValue("-tag:entity_links -tag:library");
    await waitFor(() => expect(names(list)).toEqual(["party", "x_entity_links"]));
    expect(screen.getByTestId("tables-tag-filter")).toHaveAccessibleName("Tag: Not generated");
    await choose("Not generated");
    expect(box).toHaveValue("");
    await waitFor(() => expect(names(list)).toHaveLength(4));
    await choose("library");
    expect(box).toHaveValue("tag:library");
    await waitFor(() => expect(names(list)).toEqual(["crm_library_documents"]));
    await userEvent.click(screen.getByTestId("tables-tag-filter"));
    expect(screen.queryByRole("menuitem", { name: "All", hidden: true })).toBeNull();
    // What is typed is marked as what is chosen is.
    fireEvent.change(box, { target: { value: "party or tag:dimension" } });
    expect(screen.getByTestId("tables-tag-filter")).toHaveAccessibleName("Tag: dimension");
  });

  it("offer the filter only where a table of the list carries a tag", async () => {
    TABLES = [table(23, "x_entity_links", [], view)];
    render(<TablesPage viewsOnly />);
    await screen.findByTestId("tables-list");
    expect(screen.queryByTestId("tables-tag-filter")).toBeNull();
  });
});

// REQ-1443 (amended 2026-12-24): a table a read must give a parameter says so, and is found by it.
describe("a table that needs parameters", () => {
  const parameter = (id: number, name: string, required: boolean) =>
    ({
      id,
      columnName: `_nf_${name}`,
      alias: null,
      dataType: "text",
      description: null,
      visibleTo: [],
      nativeFilterType: "query_param",
      nativeFilterRequired: required,
      requiredBySteward: false,
    }) as unknown as RegisteredTable["columns"][number];
  const names = (list: HTMLElement) =>
    ["pet_by_status", "pet_search", "pets"].filter(
      (name) => within(list).queryByText(name) !== null,
    );

  beforeEach(() => {
    TABLES = [
      table(30, "pet_by_status", [], {
        columns: [parameter(1, "limit", false), parameter(2, "status", true)],
        derivedTags: ["parameterized"],
      }),
      table(31, "pet_search", [], { columns: [parameter(3, "name", false)] }),
      table(32, "pets", []),
    ];
  });

  it("carries one badge, the tag's, naming its parameters with the required first", async () => {
    render(<TablesPage />);
    const list = await screen.findByTestId("tables-list");
    const badge = await within(list).findByTestId("tables-needs-params-pet_by_status");
    expect(badge).toHaveTextContent(t("tablesPage.tagName.parameterized"));
    expect(badge).toHaveAttribute(
      "title",
      t("parametersPanel.needsBadgeTitleOptional", { parameters: "status", optional: "limit" }),
    );
    expect(within(list).getAllByText(t("tablesPage.tagName.parameterized"))).toHaveLength(1);
  });

  it("is what the filter lists by the tag, which no generated view is", async () => {
    render(<TablesPage />);
    const list = await screen.findByTestId("tables-list");
    expect(names(list)).toHaveLength(3);
    await userEvent.click(screen.getByTestId("tables-tag-filter"));
    expect(
      screen.queryByRole("menuitem", { name: t("tablesPage.tagName.not_generated"), hidden: true }),
    ).toBeNull();
    await userEvent.click(
      await screen.findByRole("menuitem", {
        name: t("tablesPage.tagName.parameterized"),
        hidden: true,
      }),
    );
    expect(screen.getByTestId("filter-input")).toHaveValue("tag:parameterized");
    // Kept for the next visit, as what is typed is.
    expect(getStored("filter./.filter-input")).toBe("tag:parameterized");
    await waitFor(() => expect(names(list)).toEqual(["pet_by_status"]));
  });
});

// REQ-1443 (amended 2026-12-25): a row is found by tag:NAME for each tag, never by a like name.
describe("the search by tag", () => {
  it("tag:fact lists the facts, not a table only named manufacturer", async () => {
    TABLES = [
      table(40, "sales_fact", [], { modelingRole: "fact", derivedTags: ["fact"] }),
      table(41, "manufacturer", []),
    ];
    render(<TablesPage />);
    const list = await screen.findByTestId("tables-list");
    const box = screen.getByTestId("filter-input");
    fireEvent.change(box, { target: { value: "fact" } });
    expect(within(list).getByText("manufacturer")).toBeInTheDocument();
    fireEvent.change(box, { target: { value: "tag:fact" } });
    await waitFor(() => expect(within(list).queryByText("manufacturer")).toBeNull());
    expect(within(list).getByText("sales_fact")).toBeInTheDocument();
  });
});

describe("suggestion badge", () => {
  it("shows a table's suggestion count and opens that table's suggestions", async () => {
    suggestionCounts.mockResolvedValue([
      { table_id: 8, domain_id: "sales", table_name: "orders", suggestions: 2 },
    ]);
    tableSuggestions.mockResolvedValue([
      {
        id: 31,
        domain_id: "sales",
        tables: ["customers", "orders"],
        reason: "segments",
        suggested_by: "ana",
        recipients: ["ben"],
        created_at: "2026-11-24T10:00:00+00:00",
      },
    ]);
    render(<TablesPage />);
    const list = await screen.findByTestId("tables-list");
    const badge = await within(list).findByTestId("table-suggestions-sales.orders");
    expect(badge).toHaveTextContent("2");
    expect(badge).toHaveAttribute("title", t("suggestProduct.badgeTitle", { count: 2 }));
    expect(within(list).queryByTestId("table-suggestions-sales.trades")).toBeNull();
    await userEvent.click(badge);
    expect(
      await screen.findByText(t("suggestProduct.listTitle", { table: "sales.orders" })),
    ).toBeInTheDocument();
    const row = await screen.findByTestId("table-suggestion-31");
    expect(row).toHaveTextContent("ana");
    expect(row).toHaveTextContent("customers, orders");
    expect(row).toHaveTextContent("segments");
    expect(tableSuggestions).toHaveBeenCalledWith("sales", "orders");
  });

  it("is not drawn when the caller receives no suggestion", async () => {
    render(<TablesPage />);
    const list = await screen.findByTestId("tables-list");
    await waitFor(() => expect(suggestionCounts).toHaveBeenCalled());
    expect(within(list).queryByTestId(/^table-suggestions-/)).toBeNull();
  });
});

describe("names listed in other domains", () => {
  it("are shown under the list as domain.table and column names, nothing more", async () => {
    render(<TablesPage />);
    const listed = await screen.findByTestId("tables-listed-names");
    expect(listed).toHaveTextContent(t("tablesPage.listedElsewhere"));
    expect(listed).toHaveTextContent("hr.staff: id, title");
  });

  it("each offer to suggest a product, of the tables listed in its domain", async () => {
    render(<TablesPage />);
    const listed = await screen.findByTestId("tables-listed-names");
    await userEvent.click(within(listed).getByTestId("suggest-product-hr.staff"));
    // A closed Mantine Modal keeps its root, so wait for the dialog's title, not the root.
    expect(
      await screen.findByText(t("suggestProduct.title", { domain: "hr" })),
    ).toBeInTheDocument();
    const dialog = screen.getByTestId("suggest-product-modal");
    expect(within(dialog).getByText("staff")).toBeInTheDocument(); // the chosen table, picked
    await userEvent.click(within(dialog).getByTestId("suggest-product-tables"));
    // The dropdown is mid-transition in jsdom, so its options are queried hidden.
    expect(
      await screen.findByRole("option", { name: "payroll", hidden: true }),
    ).toBeInTheDocument();
    expect(screen.queryByRole("menuitem", { name: "jobs", hidden: true })).toBeNull(); // another domain's
  });

  it("are not shown in the Views list", async () => {
    render(<TablesPage viewsOnly />);
    await screen.findByTestId("tables-list");
    expect(screen.queryByTestId("tables-listed-names")).toBeNull();
  });
});

describe("the detail panel of a table that keeps history", () => {
  it("says so, and links to query it as of or as recorded in the SQL explorer", async () => {
    render(<TablesPage />);
    const list = await screen.findByTestId("tables-list");
    await userEvent.click(within(list).getByText("trades"));
    const note = await screen.findByTestId("table-keeps-history");
    expect(note).toHaveTextContent(t("tableReadView.keepsHistory"));
    await userEvent.click(within(note).getByTestId("table-keeps-history-query"));
    expect(navigateTo).toHaveBeenCalledWith("/sql", {
      state: { sql: 'select * from "sales"."trades"' },
    });
  });

  it("says nothing of history for a table that keeps none", async () => {
    render(<TablesPage />);
    const list = await screen.findByTestId("tables-list");
    await userEvent.click(within(list).getByText("orders"));
    expect(await screen.findByTestId("tables-split-title")).toHaveTextContent("orders");
    expect(screen.queryByTestId("table-keeps-history")).toBeNull();
  });
});
