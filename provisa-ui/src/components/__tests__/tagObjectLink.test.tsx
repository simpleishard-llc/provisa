// Copyright (c) 2026 Kenneth Stott
// Canary: ebceb238-2b0c-4731-9225-87a7af078079
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2208: a tag assignment's citation links to the object it is on. A column's lands on its
// table's Columns section with the column in view and marked; a section's on its document's
// Sections tab at the section; a command's output column on its command's Columns section with
// the column marked.

import { describe, it, expect, vi } from "vitest";
import { render, screen, within } from "../../test-utils/render";
import type { RegisteredTable } from "../../types/admin";
import { objectHref, sectionOf } from "../tagObjectLink";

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
    capabilities: ["admin", "table_registration"],
    domainAccess: ["*"],
  }),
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

const TABLES = vi.hoisted(() => [] as RegisteredTable[]);

vi.mock("../../hooks/useRegionQueries", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../hooks/useRegionQueries")>()),
  useRegionChoices: () => ({ regions: [], connected: null }),
  useSetTableRegion: () => vi.fn(),
}));

vi.mock("../../hooks/useAdminOpsQueries", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../hooks/useAdminOpsQueries")>()),
  usePurgeCacheByTable: () => ({ purgeCacheByTable: vi.fn(), loading: false }),
  useUpdateTableRoleTtl: () => ({ updateTableRoleTtl: vi.fn(), loading: false }),
}));

vi.mock("../../hooks/useAdminQueries", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../hooks/useAdminQueries")>()),
  useTables: () => ({ tables: TABLES, loading: false, refetch: vi.fn() }),
  useTableDetails: () => ({ tables: TABLES, loading: false, refetch: vi.fn() }),
  useSources: () => ({ sources: [], loading: false, refetch: vi.fn() }),
  useDomains: () => ({
    domains: [{ id: "sales", description: "" }],
    loading: false,
    refetch: vi.fn(),
  }),
  useRoles: () => ({ roles: [], loading: false, refetch: vi.fn() }),
  useDataProducts: () => ({ dataProducts: [], loading: false, refetch: vi.fn() }),
  useAllRelationships: () => ({ relationships: [], loading: false, refetch: vi.fn() }),
  useAvailableColumnsMetadataLazy: () => ({
    fetchColumns: async () => [],
    late: null,
    starting: false,
    startingTimedOut: false,
  }),
  useRefreshPolicyPreview: () => async () => null,
  useUpdateTable: () => ({ updateTable: vi.fn(), loading: false }),
  useUpdateTableNaming: () => ({ updateTableNaming: vi.fn(), loading: false }),
  useUpdateTableCache: () => ({ updateTableCache: vi.fn(), loading: false }),
  useUpdateTableReplicate: () => ({ updateTableReplicate: vi.fn(), loading: false }),
  useUpdateTableLoadProtection: () => ({ updateTableLoadProtection: vi.fn(), loading: false }),
}));

import { TablesPage } from "../../pages/TablesPage";

function column(id: number, columnName: string): RegisteredTable["columns"][number] {
  return {
    id,
    columnName,
    visibleTo: [],
    masks: [],
    scope: "domain",
  } as unknown as RegisteredTable["columns"][number];
}

TABLES.push({
  id: 299,
  version: 1,
  sourceId: "sales-pg",
  domainId: "sales",
  schemaName: "sales",
  tableName: "orders",
  alias: null,
  columns: [column(1, "id"), column(2, "message"), column(3, "total")],
  roleTtl: [],
  writeGrants: [],
  uniqueConstraints: [],
  computedColumns: [],
  qualityCheckers: [],
  productIds: [],
  rootFields: { selectByPk: null, selectAggregate: null },
  refreshPolicySummary: { text: "cache", serving: "cache", warning: null },
  incrementalOption: { available: true, code: null, reason: null },
  writeOps: [],
  implicitMeasures: [],
  implicitDimensions: [],
  derivedTags: [],
  businessKey: [],
  mvPrimaryKey: [],
  withdrawn: false,
  sourceWithdrawn: false,
} as unknown as RegisteredTable);

describe("objectHref", () => {
  it("opens a column on its table's Columns section, the column marked", () => {
    expect(objectHref("column", "column:299:message")).toBe(
      "/tables?table=299&section=columns&column=message",
    );
    // A column name may hold a colon: only the table id is split off.
    expect(objectHref("column", "column:299:a:b")).toBe(
      "/tables?table=299&section=columns&column=a%3Ab",
    );
  });

  it("opens a section on its document's Sections tab, at the section", () => {
    expect(objectHref("section", "section:12:heading:Scope: EU")).toBe(
      "/context/documents?document=12&tab=sections&at=h%3AScope%3A+EU",
    );
    expect(objectHref("section", "section:12:page:3")).toBe(
      "/context/documents?document=12&tab=sections&at=p%3A3",
    );
    expect(sectionOf("section:12:heading:Scope: EU")).toEqual({ heading: "Scope: EU", page: null });
    expect(sectionOf("section:12:page:3")).toEqual({ heading: null, page: 3 });
  });

  it("opens a command's output column on its command's Columns section, the column marked", () => {
    expect(objectHref("command_column", "command_column:monthly_report:total")).toBe(
      "/commands?command=monthly_report&section=columns&column=total",
    );
    expect(objectHref("command_column", "command_column:monthly_report:a:b")).toBe(
      "/commands?command=monthly_report&section=columns&column=a%3Ab",
    );
  });

  it("opens any other object's panel by its key", () => {
    expect(objectHref("table", "table:299")).toBe("/tables?table=299");
    expect(objectHref("source", "source:pg")).toBe("/sources?expanded=pg");
    expect(objectHref("domain", "domain:sales")).toBe("/admin/domains?domain=sales");
  });
});

describe("a column citation's link on the Tables page", () => {
  it("brings the column into view and marks it", async () => {
    const scrolled = vi.fn();
    Element.prototype.scrollIntoView = function (this: Element) {
      scrolled(this);
    };
    render(<TablesPage />, { initialEntries: [objectHref("column", "column:299:message")] });
    const panel = await screen.findByTestId("tables-split-panel");
    const row = await within(panel).findByTestId("table-read-column-message");
    expect(row).toHaveAttribute("data-linked", "true");
    expect(row).toHaveClass("row-selected");
    expect(within(panel).getByTestId("table-read-column-total")).not.toHaveAttribute("data-linked");
    expect(scrolled).toHaveBeenCalledWith(row);
  });
});
