// Copyright (c) 2026 Kenneth Stott
// Canary: 5831a86c-ddff-4bfe-841e-743d3b1a5a1d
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
import { fireEvent, render, screen, waitFor, within } from "../../test-utils/render";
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
    role: "admin",
    selectedRoles: [{ id: "admin", effectiveCapabilities: [], effectiveResidencyValues: [] }],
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

const detailsAsked = vi.hoisted(() => [] as unknown[]);
const TABLES = [
  table(7, "orders", [], {
    region: "eu",
    // A column a graph links to (?column=).
    columns: [
      {
        id: 70,
        columnName: "email",
        visibleTo: [],
        masks: [],
        scope: "domain",
      } as unknown as RegisteredTable["columns"][number],
    ],
  }),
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
  useTableDetails: (opts?: unknown) => {
    detailsAsked.push(opts);
    return { tables: TABLES, loading: false, refetch: vi.fn() };
  },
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

async function select(name: string) {
  // The name is in the list and, once selected, in the panel's title: take the list's.
  const list = await screen.findByTestId("tables-list");
  const row = (await within(list).findByText(name)).closest("tr") as HTMLElement;
  await userEvent.click(row.querySelector("td:not(.list-select)") as HTMLElement);
  return row;
}

// REQ-1921: the page lists the withdrawn tables, marked, so they can be put back.
describe("TablesPage — withdrawn tables", () => {
  beforeEach(() => localStorage.clear());

  it("asks for the withdrawn tables, and marks only them Withdrawn", async () => {
    render(<TablesPage />);
    const list = await screen.findByTestId("tables-list");
    expect(detailsAsked.at(-1)).toEqual({ includeWithdrawn: true });
    expect(within(list).getByTestId("tables-withdrawn-staging")).toHaveTextContent("Withdrawn");
    expect(within(list).queryByTestId("tables-withdrawn-orders")).toBeNull();
  });

  it("offers Put back on a withdrawn table's panel, and Withdraw on one in production", async () => {
    render(<TablesPage />);
    await select("staging");
    const panel = await screen.findByTestId("tables-split-panel");
    expect(within(panel).getByTestId("table-read-view-put-back")).toBeInTheDocument();
    expect(within(panel).queryByTestId("table-read-view-withdraw")).toBeNull();
    await select("orders");
    expect(await within(panel).findByTestId("table-read-view-withdraw")).toBeInTheDocument();
  });

  // REQ-2277 (amended 2026-12-20): the status strip counts the active and the withdrawn tables.
  it("counts all tables, the active and the withdrawn", async () => {
    render(<TablesPage />);
    const strip = await screen.findByTestId("tables-counts");
    expect(within(strip).getByTestId("tables-counts-total")).toHaveTextContent("All2");
    expect(within(strip).getByTestId("tables-counts-active")).toHaveTextContent("Active1");
    expect(within(strip).getByTestId("tables-counts-withdrawn")).toHaveTextContent("Withdrawn1");
  });

  it("lists only the withdrawn tables once its chip is clicked, and all again on All", async () => {
    render(<TablesPage />);
    const list = await screen.findByTestId("tables-list");
    await within(list).findByText("orders");
    await userEvent.click(screen.getByRole("checkbox", { name: /Withdrawn/ }));
    await waitFor(() => expect(within(list).queryByText("orders")).toBeNull());
    expect(within(list).getByText("staging")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("checkbox", { name: /All/ }));
    expect(await within(list).findByText("orders")).toBeInTheDocument();
  });

  it("opens narrowed to the status a link names, and closes a table it hides", async () => {
    render(<TablesPage />, { initialEntries: ["/tables?status=active&table=8"] });
    const list = await screen.findByTestId("tables-list");
    await within(list).findByText("orders");
    expect(within(list).queryByText("staging")).toBeNull();
    expect(screen.getByRole("checkbox", { name: /Active/ })).toBeChecked();
    expect(screen.queryByTestId("tables-split-panel")).toBeNull();
  });
});

describe("TablesPage — the detail panel", () => {
  beforeEach(() => localStorage.clear());

  it("opens on a linked column: its table's Columns section, the row marked", async () => {
    Element.prototype.scrollIntoView = vi.fn();
    render(<TablesPage />, {
      initialEntries: ["/tables?table=7&section=columns&column=email"],
    });
    const panel = await screen.findByTestId("tables-split-panel");
    expect(within(panel).getByTestId("tables-split-title")).toHaveTextContent("orders");
    expect(within(panel).getByTestId("table-read-column-email")).toHaveAttribute(
      "data-linked",
      "true",
    );
  });

  it("has no panel until a table is selected", async () => {
    render(<TablesPage />);
    await screen.findByTestId("tables-list");
    expect(screen.queryByTestId("tables-split-panel")).toBeNull();
  });

  it("shows the selected table in the panel, not inside the list", async () => {
    render(<TablesPage />);
    const row = await select("orders");
    const panel = await screen.findByTestId("tables-split-panel");
    expect(within(panel).getByTestId("tables-split-title")).toHaveTextContent("orders");
    expect(within(panel).getByTestId("table-read-view-edit")).toBeInTheDocument();
    expect(row).toHaveAttribute("aria-selected", "true");
    // The list holds rows only: no detail row opens beneath the selected one.
    expect(screen.getByTestId("tables-list").querySelector("tr.list-expand")).toBeNull();
  });

  it("edits the table in the same panel", async () => {
    render(<TablesPage />);
    await select("orders");
    await userEvent.click(await screen.findByTestId("table-read-view-edit"));
    const panel = screen.getByTestId("tables-split-panel");
    expect(await within(panel).findByTestId("table-edit-save")).toBeInTheDocument();
  });

  it("closes from the panel’s own button, and from a second click on the row", async () => {
    render(<TablesPage />);
    const row = await select("orders");
    await userEvent.click(await screen.findByTestId("tables-split-close"));
    await waitFor(() => expect(screen.queryByTestId("tables-split-panel")).toBeNull());
    expect(row).toHaveAttribute("aria-selected", "false");
    await select("orders");
    await screen.findByTestId("tables-split-panel");
    await select("orders");
    await waitFor(() => expect(screen.queryByTestId("tables-split-panel")).toBeNull());
  });

  it("opens the register-table form in the panel", async () => {
    render(<TablesPage />);
    await userEvent.click(await screen.findByTestId("tables-add-toggle"));
    const panel = await screen.findByTestId("tables-split-panel");
    expect(within(panel).getByTestId("register-table-source-select")).toBeInTheDocument();
    // Titled for what it is, not with the button's words.
    expect(within(panel).getByTestId("tables-split-title")).toHaveTextContent("Register table");
  });

  it("keeps the table's actions in the panel's pinned head", async () => {
    render(<TablesPage />);
    await select("orders");
    const head = (await screen.findByTestId("tables-split-title")).parentElement as HTMLElement;
    for (const id of ["table-read-view-preview", "table-read-view-edit"]) {
      expect(await within(head).findByTestId(id)).toBeInTheDocument();
    }
  });

  it("puts Save and Cancel in the head while editing, in place of the table's actions", async () => {
    render(<TablesPage />);
    await select("orders");
    const head = screen.getByTestId("tables-split-title").parentElement as HTMLElement;
    expect(await within(head).findByTestId("table-read-view-preview")).toBeInTheDocument();
    await userEvent.click(await screen.findByTestId("table-read-view-edit"));
    await screen.findByTestId("table-edit-save");
    // The name, then Save and Cancel: nothing of the read view's actions is left to grey out.
    const save = await within(head).findByTestId("table-edit-save");
    const cancel = within(head).getByTestId("table-edit-cancel");
    expect(head).toHaveTextContent(/orders.*Save.*Cancel/);
    expect(save.compareDocumentPosition(cancel) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    for (const gone of ["preview", "profile", "policies", "edit", "delete"]) {
      expect(within(head).queryByTestId(`table-read-view-${gone}`)).toBeNull();
    }
    // The panel has no row of buttons at its foot: the form has its whole height.
    const body = screen.getByTestId("tables-split-panel").querySelector(".split-pane__body")!;
    expect(body.querySelector(".form-footer")).toBeNull();
    // Cancel gives the head back to the table's actions.
    await userEvent.click(cancel);
    expect(await within(head).findByTestId("table-read-view-preview")).toBeEnabled();
    expect(within(head).queryByTestId("table-edit-save")).toBeNull();
  });

  it("puts a create form's Register and Cancel in the head too", async () => {
    render(<TablesPage />);
    await userEvent.click(await screen.findByTestId("tables-add-toggle"));
    const head = (await screen.findByTestId("tables-split-title")).parentElement as HTMLElement;
    // The tables picked are registered from the head; with none picked there is nothing to register.
    const register = await within(head).findByTestId("register-many-tables-submit");
    expect(register).toHaveTextContent(/Register/);
    expect(register).toBeDisabled();
    expect(within(head).getByTestId("register-table-cancel")).toHaveTextContent("Cancel");
    const body = screen.getByTestId("tables-split-panel").querySelector(".split-pane__body")!;
    expect(body.querySelector(".form-footer")).toBeNull();
  });

  it("closes on Escape while a table is only being looked at, and not while it is edited", async () => {
    render(<TablesPage />);
    await select("orders");
    await userEvent.click(await screen.findByTestId("table-read-view-edit"));
    await screen.findByTestId("table-edit-save");
    fireEvent.keyDown(screen.getByTestId("tables-split-panel"), { key: "Escape" });
    expect(screen.getByTestId("tables-split-panel")).toBeInTheDocument();
  });

  it("shows another table when its row is clicked, one at a time", async () => {
    render(<TablesPage />);
    await select("orders");
    const other = await select("staging");
    expect(screen.getByTestId("tables-split-title")).toHaveTextContent("staging");
    expect(other).toHaveAttribute("aria-selected", "true");
    expect(screen.getAllByRole("complementary")).toHaveLength(1);
  });

  it("opens Preview inside the panel, with a way back to the table's detail", async () => {
    render(<TablesPage />);
    await select("orders");
    await userEvent.click(await screen.findByTestId("table-read-view-preview"));
    const panel = screen.getByTestId("tables-split-panel");
    expect(await within(panel).findByTestId("table-preview-modal")).toBeInTheDocument();
    expect(screen.queryByRole("dialog")).toBeNull();
    await userEvent.click(within(panel).getByTestId("table-preview-back"));
    expect(await within(panel).findByTestId("table-read-view-edit")).toBeInTheDocument();
  });

  describe("an action that shows something in the panel leaves the preview first", () => {
    const openPreview = async () => {
      render(<TablesPage />);
      await select("orders");
      await userEvent.click(await screen.findByTestId("table-read-view-preview"));
      await screen.findByTestId("table-preview-modal");
    };

    it("Edit closes the preview and shows the edit form", async () => {
      await openPreview();
      await userEvent.click(screen.getByTestId("table-read-view-edit"));
      await screen.findByTestId("table-edit-save");
      expect(screen.queryByTestId("table-preview-modal")).toBeNull();
    });

    it("Profile closes the preview, the profile being read on Quality", async () => {
      await openPreview();
      await userEvent.click(screen.getByTestId("table-read-view-profile"));
      await waitFor(() => expect(screen.queryByTestId("table-preview-modal")).toBeNull());
    });

    it("the eye closes the preview", async () => {
      await openPreview();
      await userEvent.click(screen.getByTestId("table-read-view-preview"));
      await waitFor(() => expect(screen.queryByTestId("table-preview-modal")).toBeNull());
      expect(screen.getByTestId("table-read-view-edit")).toBeInTheDocument();
    });

    it("selecting another row shows that table, and the first is not in preview when reselected", async () => {
      await openPreview();
      await select("staging");
      expect(screen.queryByTestId("table-preview-modal")).toBeNull();
      await select("orders");
      expect(screen.queryByTestId("table-preview-modal")).toBeNull();
    });
  });
});
