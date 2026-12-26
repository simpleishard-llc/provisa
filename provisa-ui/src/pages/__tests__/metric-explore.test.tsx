// Copyright (c) 2026 Kenneth Stott
// Canary: a1674923-88d5-43b8-9870-264c5ae5eaff
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1322: role-aware schema browser groups + metric-driven canvas semantic SQL.

import { noMetricLinks } from "../../test-utils/metricLinks";
import { describe, it, expect, vi } from "vitest";
import { render, screen, fireEvent, waitFor } from "../../test-utils/render";
import userEvent from "@testing-library/user-event";
import { SchemaBrowser } from "../sql/SchemaBrowser";
import { JoinCanvas } from "../sql/JoinCanvas";
import { groupModelingTables, buildSemanticMetricSql } from "../sql/sqlHelpers";
import type { Metric, RegisteredTable, TableColumn } from "../../types/admin";

// The canvas draws the joins the server approves for the acting role (GET /data/sql/approved-joins).
const approvedJoins = vi.hoisted(() => vi.fn());
vi.mock("../../api/admin", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../api/admin")>()),
  fetchApprovedJoins: approvedJoins,
}));
approvedJoins.mockResolvedValue([]);

function makeCol(overrides: Partial<TableColumn> = {}): TableColumn {
  return {
    id: 1,
    columnName: "col",
    computedSqlAlias: "col",
    computedGqlAlias: "col",
    visibleTo: [],
    masks: [],
    alias: null,
    description: null,
    dataType: null,
    nativeFilterType: null,
    isPrimaryKey: false,
    isForeignKey: false,
    isAlternateKey: false,
    scope: "public",
    isImplicitMeasure: false,
    isImplicitDimension: false,
    ...overrides,
  };
}

function makeTable(overrides: Partial<RegisteredTable> = {}): RegisteredTable {
  return {
    id: 1,
    version: 1,
    sourceId: "src1",
    domainId: "sales",
    schemaName: "public",
    tableName: "orders",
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
    refreshPolicySummary: null,
    gqlNamingConvention: null,
    watermarkColumn: null,
    changeSignal: null,
    probeQuery: null,
    probeType: null,
    columns: [],
    implicitMeasures: [],
    implicitDimensions: [],
    derivedTags: [],
    apiEndpoint: null,
    apiEndpointError: null,
    viewSql: null,
    dqContract: null,
    materialize: false,
    mvRefreshInterval: 0,
    mvDebounceQuiet: 0,
    mvDebounceMaxDelay: 5,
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
    writeGrants: [],
    uniqueConstraints: [],
    computedColumns: [],
    graphqlFieldName: null,
    timeTravel: null,
    dqDataset: null,
    qualityCheckers: [],
    modelingRole: null,
    ...overrides,
  };
}

const factTable = makeTable({
  id: 1,
  tableName: "orders",
  modelingRole: "fact",
  columns: [makeCol({ id: 1, columnName: "amount", computedSqlAlias: "amount" })],
});
const dimTable = makeTable({
  id: 2,
  tableName: "customers",
  modelingRole: "dimension",
  columns: [makeCol({ id: 2, columnName: "region", computedSqlAlias: "region" })],
});
const plainTable = makeTable({ id: 3, tableName: "audit_log", modelingRole: null });

const revenueMetric: Metric = {
  name: "revenue",
  expression: "SUM(orders.amount)",
  datatype: "numeric",
  description: "Total revenue",
  aiContext: null,
  visibleTo: ["admin"],
  fromFact: "orders",
  term: null,
  // The server's list (compiler/metric_dimensions.py), never worked out by the UI (REQ-1319).
  dimensions: ["orders.status", "customers.region"],
  domains: ["sales"],
  owners: [],
  public: false,
  ...noMetricLinks("SUM(orders.amount)"),
};

describe("groupModelingTables", () => {
  it("splits tables into facts and dimensions by modelingRole", () => {
    const { facts, dimensions } = groupModelingTables([factTable, dimTable, plainTable]);
    expect(facts.map((t) => t.tableName)).toEqual(["orders"]);
    expect(dimensions.map((t) => t.tableName)).toEqual(["customers"]);
  });
});

describe("SchemaBrowser modeling groups (REQ-1322)", () => {
  function renderBrowser() {
    const insertAtCursor = vi.fn();
    render(
      <SchemaBrowser
        sidebarOpen
        setSidebarOpen={vi.fn()}
        domainGroups={{ sales: [factTable, dimTable, plainTable] }}
        domainMap={{}}
        expandedDomains={new Set()}
        expandedTables={new Set()}
        domainPages={{}}
        topTab="sql"
        insertAtCursor={insertAtCursor}
        toggleDomain={vi.fn()}
        toggleTable={vi.fn()}
        setDomainPages={vi.fn()}
        metrics={[revenueMetric]}
        tables={[factTable, dimTable, plainTable]}
      />,
    );
    return { insertAtCursor };
  }

  it("renders Metrics / Facts / Dimensions groups with the right members", async () => {
    const user = userEvent.setup();
    renderBrowser();
    // Metrics group is open by default and lists the metric
    expect(screen.getByTestId("schema-metric-revenue")).toBeInTheDocument();

    await user.click(screen.getByTestId("schema-group-facts"));
    expect(screen.getByTestId("schema-fact-table-orders")).toBeInTheDocument();
    expect(screen.queryByTestId("schema-fact-table-customers")).not.toBeInTheDocument();
    expect(screen.queryByTestId("schema-fact-table-audit_log")).not.toBeInTheDocument();

    await user.click(screen.getByTestId("schema-group-dimensions"));
    expect(screen.getByTestId("schema-dimension-table-customers")).toBeInTheDocument();
    expect(screen.queryByTestId("schema-dimension-table-orders")).not.toBeInTheDocument();

    // Tables also stay in their domain groups
    expect(screen.getByTestId("schema-domain-sales")).toBeInTheDocument();
  });

  it("clicking a metric inserts the semantic query", async () => {
    const user = userEvent.setup();
    const { insertAtCursor } = renderBrowser();
    await user.click(screen.getByTestId("schema-metric-revenue"));
    expect(insertAtCursor).toHaveBeenCalledWith("SELECT value FROM metrics.revenue");
  });
});

describe("JoinCanvas metric drop (REQ-1322 / REQ-1321)", () => {
  function dropMetric(name: string) {
    fireEvent.drop(screen.getByTestId("join-canvas"), {
      dataTransfer: {
        getData: (key: string) => (key === "metricName" ? name : ""),
      },
      clientX: 200,
      clientY: 200,
    });
  }

  function renderCanvas() {
    const onGenerateSql = vi.fn();
    render(
      <JoinCanvas
        tables={[factTable, dimTable, plainTable]}
        metrics={[revenueMetric]}
        onGenerateSql={onGenerateSql}
      />,
    );
    return { onGenerateSql };
  }

  it("renders a metric card listing exactly the server's dimensions", () => {
    renderCanvas();
    dropMetric("revenue");
    const card = screen.getByTestId("canvas-metric-card-revenue");
    const listed = [...card.querySelectorAll("[data-testid^='canvas-metric-dim-revenue-']")].map(
      (el) => el.getAttribute("data-testid")?.slice("canvas-metric-dim-revenue-".length),
    );
    // Not the measure orders.amount the expression references, nor any column the UI might
    // reach by walking relationships itself.
    expect(listed).toEqual(["orders.status", "customers.region"]);
  });

  it("labels a role-playing dimension readably; checking it sends its path name", async () => {
    // REQ-1319 (amended 2026-12-04): dim_date reached by order and ship dates, once per path.
    const user = userEvent.setup();
    const onGenerateSql = vi.fn();
    render(
      <JoinCanvas
        tables={[factTable]}
        metrics={[
          { ...revenueMetric, dimensions: ["order_date.dim_date.year", "ship_date.dim_date.year"] },
        ]}
        onGenerateSql={onGenerateSql}
      />,
    );
    dropMetric("revenue");
    expect(screen.getByText("dim_date.year (order_date)")).toBeInTheDocument();
    expect(screen.getByText("dim_date.year (ship_date)")).toBeInTheDocument();
    await user.click(screen.getByTestId("canvas-metric-dim-revenue-ship_date.dim_date.year"));
    await user.click(screen.getByText("→ SQL"));
    expect(onGenerateSql).toHaveBeenLastCalledWith(
      "SELECT ship_date.dim_date.year, value\nFROM metrics.revenue\nGROUP BY ship_date.dim_date.year",
    );
  });

  it("says a metric has no dimensions when the server lists none", () => {
    render(
      <JoinCanvas
        tables={[factTable]}
        metrics={[{ ...revenueMetric, dimensions: [] }]}
        onGenerateSql={vi.fn()}
      />,
    );
    dropMetric("revenue");
    expect(screen.getByText("No related dimension columns found")).toBeInTheDocument();
  });

  it("generates exactly the semantic SQL — no joins, no aggregation", async () => {
    const user = userEvent.setup();
    const { onGenerateSql } = renderCanvas();
    dropMetric("revenue");

    // No dims checked → bare semantic query
    await user.click(screen.getByText("→ SQL"));
    expect(onGenerateSql).toHaveBeenLastCalledWith("SELECT value FROM metrics.revenue");

    // Check a dimension → SELECT dim, value ... GROUP BY dim
    await user.click(screen.getByTestId("canvas-metric-dim-revenue-customers.region"));
    await user.click(screen.getByText("→ SQL"));
    expect(onGenerateSql).toHaveBeenLastCalledWith(
      "SELECT customers.region, value\nFROM metrics.revenue\nGROUP BY customers.region",
    );
    // Never contains a JOIN or aggregate emitted by the UI
    const sql = onGenerateSql.mock.calls.at(-1)![0] as string;
    expect(sql).not.toMatch(/\bJOIN\b/i);
    expect(sql).not.toMatch(/\bSUM\s*\(/i);
  });
});

describe("buildSemanticMetricSql", () => {
  it("emits the exact semantic form", () => {
    expect(buildSemanticMetricSql("m", [])).toBe("SELECT value FROM metrics.m");
    expect(buildSemanticMetricSql("m", ["a.b", "c.d"])).toBe(
      "SELECT a.b, c.d, value\nFROM metrics.m\nGROUP BY a.b, c.d",
    );
  });
});

describe("JoinCanvas join removal", () => {
  const ordersT = makeTable({
    id: 1,
    tableName: "orders",
    columns: [makeCol({ id: 1, columnName: "customer_id", computedSqlAlias: "customer_id" })],
  });
  const customersT = makeTable({
    id: 2,
    tableName: "customers",
    columns: [makeCol({ id: 2, columnName: "id", computedSqlAlias: "id" })],
  });
  function dropTable(name: string, x: number) {
    fireEvent.drop(screen.getByTestId("join-canvas"), {
      dataTransfer: { getData: (key: string) => (key === "tableName" ? name : "") },
      clientX: x,
      clientY: 200,
    });
  }

  it("draws the one join the server approves for the pair, and removing it clears the diagram", async () => {
    // The server lists each approved pair once, however many ways the relationship is registered.
    approvedJoins.mockResolvedValueOnce([
      { fromTableId: 1, fromColumn: "customer_id", toTableId: 2, toColumn: "id" },
    ]);
    render(<JoinCanvas tables={[ordersT, customersT]} metrics={[]} onGenerateSql={vi.fn()} />);
    await waitFor(() => expect(approvedJoins).toHaveBeenCalled());
    await Promise.resolve();
    dropTable("customers", 100);
    dropTable("orders", 500);
    const id = "orders__customer_id__customers__id";
    expect(screen.getAllByTestId(`canvas-join-line-${id}`)).toHaveLength(1);
    fireEvent.click(screen.getByTestId(`canvas-join-remove-${id}`));
    expect(screen.queryByTestId(`canvas-join-line-${id}`)).not.toBeInTheDocument();
    expect(screen.queryByTestId(`canvas-join-remove-${id}`)).not.toBeInTheDocument();
  });
});
