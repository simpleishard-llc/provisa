// Copyright (c) 2026 Kenneth Stott
// Canary: d810f435-8ff6-45df-a18b-04b25580f954
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-968: the forced-run control. A landed table can be rebuilt on demand — the operator says why,
// and that reason rides on the posted event as the audit record of who forced the rebuild.

import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, waitFor } from "../../test-utils/render";
import userEvent from "@testing-library/user-event";
import type { RegisteredTable } from "../../types/admin";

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

vi.mock("../../context/AuthContext", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../context/AuthContext")>();
  return {
    ...actual,
    useAuth: () => ({
      role: "admin",
      selectedRoles: ["admin"],
      // The org administrator's rights: no capability stands in for them (REQ-1327).
      capabilities: actual.DEFAULT_ADMIN_ROLE.effectiveCapabilities,
      domainAccess: ["*"],
    }),
  };
});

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
  serving: "live" | "scheduled" | "cache" | "frozen",
): RegisteredTable {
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
    cacheTtl: null,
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
  };
}

// Stable identities: TablesPage's reload() is a useCallback keyed on the refetch fns and an effect
// is keyed on `tables`, so a fresh array or fn per render would loop.
const TABLES = [table(7, "orders", "scheduled"), table(8, "prices", "live")];
const SOURCES = [
  {
    id: "sales-pg",
    type: "postgresql",
    host: "localhost",
    port: 5432,
    database: "sales",
    username: "admin",
    dialect: "postgresql",
    cacheEnabled: false,
    cacheTtl: null,
    allowedDomains: [],
    namingConvention: null,
    path: null,
    description: "",
  },
];
const DOMAINS = [{ id: "sales", description: "Sales data" }];
const ROLES = [
  { id: "admin", capabilities: ["admin"], effectiveCapabilities: ["admin"], domainAccess: ["*"] },
];
const forceRegen = vi.fn();

// What the server reports of replica builds; null as for a caller who may not read them.
const replicaBuilds = vi.hoisted(() => ({
  reported: null as unknown,
  asked: [] as ({ watching: boolean } | undefined)[],
}));

vi.mock("../../hooks/useAdminOpsQueries", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../hooks/useAdminOpsQueries")>()),
  usePurgeCacheByTable: () => ({ purgeCacheByTable: vi.fn(), loading: false }),
  useReplicaBuilds: (list?: { watching: boolean }) => {
    replicaBuilds.asked.push(list);
    return { replicaBuilds: replicaBuilds.reported, loading: false, refetch: vi.fn() };
  },
}));

vi.mock("../../hooks/useAdminQueries", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../hooks/useAdminQueries")>()),
  useTables: () => ({ tables: TABLES, loading: false, refetch: vi.fn() }),
  useTableDetails: () => ({ tables: TABLES, loading: false, refetch: vi.fn() }),
  useSources: () => ({ sources: SOURCES, loading: false, refetch: vi.fn() }),
  useDomains: () => ({ domains: DOMAINS, loading: false, refetch: vi.fn() }),
  useRoles: () => ({ roles: ROLES, loading: false, refetch: vi.fn() }),
  useDataProducts: () => ({ dataProducts: [], loading: false, refetch: vi.fn() }), // REQ-1634
  useAllRelationships: () => ({ relationships: [], loading: false, refetch: vi.fn() }),
  useForceRegen: () => ({ forceRegen, loading: false }),
}));

import { TablesPage } from "../TablesPage";

function renderPage() {
  return render(<TablesPage />);
}

describe("TablesPage — forced run (REQ-968)", () => {
  beforeEach(() => {
    replicaBuilds.reported = null;
    forceRegen.mockReset();
    forceRegen.mockResolvedValue({ success: true, message: "" });
  });

  it("offers the control on a landed table and not on a live one", async () => {
    renderPage();
    expect(await screen.findByTestId("tables-run-now-orders")).toBeInTheDocument();
    // Nothing lands a live table, so a forced run has no rows to rebuild.
    expect(screen.queryByTestId("tables-run-now-prices")).not.toBeInTheDocument();
  });

  it("sends the operator's reason with the table and confirms the queued run", async () => {
    renderPage();
    await userEvent.click(await screen.findByTestId("tables-run-now-orders"));

    const submit = await screen.findByTestId("run-now-submit");
    // The reason is the audit record, so an empty one cannot be submitted.
    expect(submit).toBeDisabled();

    await userEvent.type(await screen.findByTestId("run-now-reason"), "bad overnight load");
    await waitFor(() => expect(submit).toBeEnabled());
    await userEvent.click(submit);

    expect(forceRegen).toHaveBeenCalledWith(7, "bad overnight load");
    expect(await screen.findByTestId("tables-regen-queued")).toHaveTextContent("sales.orders");
  });

  it("reports a refusal instead of claiming the run was queued", async () => {
    forceRegen.mockResolvedValue({
      success: false,
      message: "sales.orders federates live — it has no landed rows to regenerate",
    });
    renderPage();
    await userEvent.click(await screen.findByTestId("tables-run-now-orders"));
    await userEvent.type(await screen.findByTestId("run-now-reason"), "why not");
    await userEvent.click(await screen.findByTestId("run-now-submit"));

    expect(await screen.findByTestId("tables-error")).toHaveTextContent(/no landed rows/);
    expect(screen.queryByTestId("tables-regen-queued")).not.toBeInTheDocument();
  });
});

describe("TablesPage — a table that is replicating says so", () => {
  const reported = (state: string) => ({
    builds: [
      { sourceId: "sales-pg", schemaName: "sales", tableName: "orders", state, buildNotes: [] },
      {
        sourceId: "sales-pg",
        schemaName: "sales",
        tableName: "prices",
        state: "idle",
        buildNotes: [],
      },
    ],
    convergenceError: null,
    convergenceErrorAt: null,
  });
  const row = (name: string) =>
    document.querySelector(`[data-table-row="sales-pg.${name}"]`) as HTMLElement;

  beforeEach(() => {
    replicaBuilds.reported = reported("building");
    replicaBuilds.asked.length = 0;
  });

  it("in its row of the list, beside its name, and in no other row", async () => {
    renderPage();
    const mark = await screen.findByTestId("replicating-orders");
    expect(row("orders")).toContainElement(mark);
    expect(mark).toHaveTextContent("Replicating");
    // Beside the name, in the name's own cell: no cell or line is added to the row.
    expect(mark.closest("td")).toHaveTextContent("orders");
    expect(row("orders").querySelectorAll("td")).toHaveLength(
      row("prices").querySelectorAll("td").length,
    );
    expect(screen.queryByTestId("replicating-prices")).toBeNull();
  });

  it("and at the start of its detail's row of actions once the row is opened", async () => {
    renderPage();
    await screen.findByTestId("replicating-orders");
    await userEvent.click(row("orders"));
    const edit = await screen.findByTestId("table-read-view-edit");
    const marks = screen.getAllByTestId("replicating-orders");
    expect(marks).toHaveLength(2);
    const actions = edit.parentElement as HTMLElement;
    expect(actions.firstElementChild).toBe(marks[1]);
    // One request serves every row; it is asked for often once a detail is open.
    expect(replicaBuilds.asked.at(-1)).toEqual({ watching: true });
    expect(replicaBuilds.asked[0]).toEqual({ watching: false });
  });

  // REQ-1921: there is no draft state. A withdrawn table's row draws the mark from the build the
  // server reports, as any row does: the list judges nothing of a replica itself.
  it("on a withdrawn table's row like any other: the mark follows the build reported", async () => {
    const withdrawn = TABLES.map((t) => (t.tableName === "orders" ? { ...t, withdrawn: true } : t));
    TABLES.splice(0, TABLES.length, ...withdrawn);
    try {
      renderPage();
      const mark = await screen.findByTestId("replicating-orders");
      expect(row("orders")).toContainElement(mark);
    } finally {
      TABLES.splice(0, TABLES.length, ...withdrawn.map((t) => ({ ...t, withdrawn: false })));
    }
  });

  it.each(["failed", "requested", "idle"])("not when its build is %s", async (state) => {
    replicaBuilds.reported = reported(state);
    renderPage();
    await screen.findByTestId("tables-run-now-orders");
    expect(screen.queryByTestId("replicating-orders")).toBeNull();
  });

  it("and a caller who may not read builds simply sees none", async () => {
    replicaBuilds.reported = null;
    renderPage();
    await screen.findByTestId("tables-run-now-orders");
    expect(screen.queryByTestId("replicating-orders")).toBeNull();
    await userEvent.click(row("orders"));
    await screen.findByTestId("table-read-view-edit");
    expect(screen.queryByTestId("replicating-orders")).toBeNull();
  });
});
