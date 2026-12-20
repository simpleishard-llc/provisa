// Copyright (c) 2026 Kenneth Stott
// Canary: 385707f2-910f-47f8-8722-1ab98e17bb72
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277 (amended 2026-12-18): a system domain is selected only by the user; (amended
// 2026-12-19) entities is never in the selection at all. Maintainer
// 2026-12-19: with pet-store and shelter selected, following a Documents Cited-by link to a column
// (/tables?table=299) ticked the system domain "entities" in the navbar's Domains picker.

import { describe, it, expect, vi, beforeEach } from "vitest";
import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { Link, Route, Routes } from "react-router-dom";
import { render } from "../test-utils/render";
import type { RegisteredTable } from "../types/admin";
import { DomainFilterProvider, useDomainFilter } from "../context/DomainFilterContext";
import { getStoredJson, setStored } from "../lib/browserStorage";
import {
  CHECKED_DOMAINS_KEY,
  CHOSEN_SYSTEM_DOMAINS_KEY,
  KNOWN_DOMAINS_KEY,
} from "../lib/domainFilterKeys";
import { objectHref } from "../components/tagObjectLink";
import { NavBarDomainList } from "../components/NavBarDomainList";
import { Menu } from "@mantine/core";
import { useEffect } from "react";

vi.mock("../context/AuthContext", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../context/AuthContext")>()),
  useAuth: () => ({
    role: "admin",
    selectedRoles: [{ id: "admin", domain_access: ["*"] }],
    actingRoles: ["admin"],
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
    naming: { domain_prefix: false, convention: "none", use_domains: true },
  }),
}));

const registerTable = vi.hoisted(() => vi.fn());
const SERVED = ["entities", "meta", "ontology", "ops", "pet-store", "shelter"];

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
  domains: SERVED.map((id) => ({ id, description: "" })),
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

function Selection() {
  const { checkedDomains } = useDomainFilter();
  return <div data-testid="checked">{[...checkedDomains].sort().join(",")}</div>;
}

function Documents() {
  // The Cited-by tab's link to a tag assignment on a column of table 299.
  return <Link to={objectHref("column", "column:299:name")}>name</Link>;
}

function renderApp() {
  return render(
    <DomainFilterProvider>
      <Selection />
      <Routes>
        <Route path="/context/documents" element={<Documents />} />
        <Route path="/tables" element={<TablesPage />} />
      </Routes>
    </DomainFilterProvider>,
    { initialEntries: ["/context/documents?document=4"] },
  );
}

async function checked(): Promise<string> {
  const el = screen.getByTestId("checked");
  await waitFor(() => expect(el.textContent).not.toBe(""));
  return el.textContent!;
}

beforeEach(() => {
  localStorage.clear();
  setStored(CHECKED_DOMAINS_KEY, JSON.stringify(["pet-store", "shelter"]));
  setStored(KNOWN_DOMAINS_KEY, JSON.stringify(SERVED));
  // @ts-expect-error -- jsdom has no fetch; the provider asks /data/domains as each role
  global.fetch = vi.fn(() => Promise.resolve({ json: () => Promise.resolve(SERVED) }));
});

describe("following a Documents Cited-by link to a column's table (REQ-2277)", () => {
  it("opens a table of a selected domain and selects nothing", async () => {
    TABLES.tables = [view(299, "t299", { domainId: "pet-store", sourceId: "sales-pg" })];
    renderApp();
    expect(await checked()).toBe("pet-store,shelter");
    await userEvent.click(screen.getByRole("link", { name: "name" }));
    await waitFor(() =>
      expect(document.querySelector('[data-table-row="sales-pg.t299"]')).toHaveAttribute(
        "aria-selected",
        "true",
      ),
    );
    expect(await checked()).toBe("pet-store,shelter");
    expect(getStoredJson<string[]>(CHOSEN_SYSTEM_DOMAINS_KEY) ?? []).toEqual([]);
  });

  it("opens an entities table whatever the picker holds, selecting nothing", async () => {
    // REQ-2277 (amended 2026-12-19, ENTITIES IS NEVER A SELECTION): an entities table is not
    // narrowed by the domain filter, so rule 9 has nothing to say and no Add entities action.
    TABLES.tables = [view(299, "t299", { domainId: "entities", sourceId: "sales-pg" })];
    renderApp();
    expect(await checked()).toBe("pet-store,shelter");
    await userEvent.click(screen.getByRole("link", { name: "name" }));
    await waitFor(() =>
      expect(document.querySelector('[data-table-row="sales-pg.t299"]')).toHaveAttribute(
        "aria-selected",
        "true",
      ),
    );
    expect(screen.queryByTestId("detail-out-of-list")).toBeNull();
    expect(screen.queryByText("Add entities to the view")).toBeNull();
    expect(await checked()).toBe("pet-store,shelter");
    expect(getStoredJson<string[]>(CHOSEN_SYSTEM_DOMAINS_KEY) ?? []).toEqual([]);
  });
});

describe("entities is never in the domain selection (REQ-2277, amended 2026-12-19)", () => {
  it("restores a stored selection and chosen list without entities", async () => {
    setStored(CHECKED_DOMAINS_KEY, JSON.stringify(["pet-store", "shelter", "entities", "meta"]));
    setStored(CHOSEN_SYSTEM_DOMAINS_KEY, JSON.stringify(["entities", "meta"]));
    renderApp();
    expect(await checked()).toBe("meta,pet-store,shelter");
    expect(getStoredJson<string[]>(CHOSEN_SYSTEM_DOMAINS_KEY)).toEqual(["meta"]);
    expect(getStoredJson<string[]>(CHECKED_DOMAINS_KEY)).not.toContain("entities");
  });

  it("refuses to check entities", async () => {
    const grabbed: { ensure: ((id: string) => void) | null } = { ensure: null };
    function Grab() {
      const { ensureDomainChecked } = useDomainFilter();
      useEffect(() => {
        grabbed.ensure = ensureDomainChecked;
      });
      return null;
    }
    render(
      <DomainFilterProvider>
        <Selection />
        <Grab />
      </DomainFilterProvider>,
    );
    expect(await checked()).toBe("pet-store,shelter");
    expect(() => grabbed.ensure!("entities")).toThrow(/entities/);
    expect(await checked()).toBe("pet-store,shelter");
    expect(getStoredJson<string[]>(CHOSEN_SYSTEM_DOMAINS_KEY) ?? []).toEqual([]);
  });

  it("is not listed in the navbar Domains picker", () => {
    render(
      <Menu opened withinPortal={false}>
        <Menu.Dropdown>
          <NavBarDomainList
            domains={SERVED}
            checkedDomains={new Set(["pet-store"])}
            onToggle={() => {}}
          />
        </Menu.Dropdown>
      </Menu>,
    );
    expect(screen.getByTestId("navbar-domain-item-meta")).toBeInTheDocument();
    expect(screen.getByTestId("navbar-domain-item-pet-store")).toBeInTheDocument();
    expect(screen.queryByTestId("navbar-domain-item-entities")).toBeNull();
  });
});
