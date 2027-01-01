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
import { useState } from "react";
import { describe, it, expect, vi } from "vitest";
import { render, screen, fireEvent, waitFor } from "../../test-utils/render";
import userEvent from "@testing-library/user-event";
import { SchemaBrowser } from "../sql/SchemaBrowser";
import { JoinCanvas } from "../sql/JoinCanvas";
import { groupModelingTables, buildSemanticMetricSql } from "../sql/sqlHelpers";
import type { Metric, RegisteredTable, TableColumn } from "../../types/admin";
import type { SqlCanvasModel } from "../../api/admin";

// REQ-2429: the canvas draws what the server reads of the statement (POST /data/sql/canvas) and
// writes each edit through it (POST /data/sql/canvas/edit). Here the server reads a metric query
// as its metric and chosen dimensions (sql_canvas.canvas_of), and a table query as below.
const canvasApi = vi.hoisted(() => ({ read: vi.fn(), edit: vi.fn() }));
vi.mock("../../api/admin", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../api/admin")>()),
  fetchSqlCanvas: canvasApi.read,
  editSqlCanvas: canvasApi.edit,
}));

const EMPTY_CANVAS: SqlCanvasModel = {
  tables: [],
  joins: [],
  joinTypes: [],
  columns: [],
  expressions: [],
  metric: null,
  also: [],
  editable: true,
  error: null,
};

/** The server's reading of a semantic metric query (REQ-1322). */
function readMetric(sql: string): SqlCanvasModel {
  const m = sql.match(
    /^SELECT ([\s\S]*?),? ?value\nFROM metrics\.(\w+)|^SELECT value FROM metrics\.(\w+)$/,
  );
  if (!m) return EMPTY_CANVAS;
  if (m[3]) return { ...EMPTY_CANVAS, metric: { name: m[3], dimensions: [] }, editable: false };
  return {
    ...EMPTY_CANVAS,
    metric: { name: m[2], dimensions: m[1].split(", ").filter(Boolean) },
    editable: false,
  };
}
canvasApi.read.mockImplementation(async (sql: string) => readMetric(sql));
/** The server's edit of a metric query (sql_canvas.edit_statement): a dimension chosen or not. */
async function editMetric(sql: string, edit: { op: string; dimension?: string }) {
  const drawn = readMetric(sql).metric!;
  const dim = edit.dimension!;
  const dims = drawn.dimensions.includes(dim)
    ? drawn.dimensions.filter((d) => d !== dim)
    : [...drawn.dimensions, dim];
  const next = buildSemanticMetricSql(drawn.name, dims);
  return { sql: next, canvas: readMetric(next) };
}
canvasApi.edit.mockImplementation(editMetric);

/** The SQL page's hold of the statement: the canvas shows it and writes it back. */
function CanvasOnSql(props: { tables: RegisteredTable[]; metrics: Metric[]; initial?: string }) {
  const [sql, setSql] = useState(props.initial ?? "");
  return (
    <>
      <JoinCanvas
        tables={props.tables}
        metrics={props.metrics}
        sql={sql}
        onSqlChange={setSql}
        domains={null}
        active
      />
      <pre data-testid="statement">{sql}</pre>
    </>
  );
}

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
    freshnessCommand: null,
    freshnessUnknown: null,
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

  const statement = () => screen.getByTestId("statement").textContent;

  it("renders a metric card listing exactly the server's dimensions", async () => {
    render(<CanvasOnSql tables={[factTable, dimTable, plainTable]} metrics={[revenueMetric]} />);
    dropMetric("revenue");
    const card = await screen.findByTestId("canvas-metric-card-revenue");
    const listed = [...card.querySelectorAll("[data-testid^='canvas-metric-dim-revenue-']")].map(
      (el) => el.getAttribute("data-testid")?.slice("canvas-metric-dim-revenue-".length),
    );
    // Not the measure orders.amount the expression references, nor any column the UI might
    // reach by walking relationships itself.
    expect(listed).toEqual(["orders.status", "customers.region"]);
  });

  it("labels a role-playing dimension readably; checking it writes its path name", async () => {
    // REQ-1319 (amended 2026-12-04): dim_date reached by order and ship dates, once per path.
    const user = userEvent.setup();
    render(
      <CanvasOnSql
        tables={[factTable]}
        metrics={[
          { ...revenueMetric, dimensions: ["order_date.dim_date.year", "ship_date.dim_date.year"] },
        ]}
      />,
    );
    dropMetric("revenue");
    expect(await screen.findByText("dim_date.year (order_date)")).toBeInTheDocument();
    expect(screen.getByText("dim_date.year (ship_date)")).toBeInTheDocument();
    await user.click(screen.getByTestId("canvas-metric-dim-revenue-ship_date.dim_date.year"));
    expect(canvasApi.edit).toHaveBeenLastCalledWith("SELECT value FROM metrics.revenue", {
      op: "toggleDimension",
      dimension: "ship_date.dim_date.year",
    });
    await waitFor(() => expect(statement()).not.toBe("SELECT value FROM metrics.revenue"));
    expect(statement()).toBe(
      "SELECT ship_date.dim_date.year, value\nFROM metrics.revenue\nGROUP BY ship_date.dim_date.year",
    );
  });

  it("says a metric has no dimensions when the server lists none", async () => {
    render(<CanvasOnSql tables={[factTable]} metrics={[{ ...revenueMetric, dimensions: [] }]} />);
    dropMetric("revenue");
    expect(await screen.findByText("No related dimension columns found")).toBeInTheDocument();
  });

  it("writes exactly the semantic SQL — no joins, no aggregation", async () => {
    const user = userEvent.setup();
    render(<CanvasOnSql tables={[factTable, dimTable, plainTable]} metrics={[revenueMetric]} />);
    dropMetric("revenue");
    // No dims checked → bare semantic query
    expect(statement()).toBe("SELECT value FROM metrics.revenue");
    // Check a dimension → SELECT dim, value ... GROUP BY dim
    await user.click(await screen.findByTestId("canvas-metric-dim-revenue-customers.region"));
    await waitFor(() => expect(statement()).not.toBe("SELECT value FROM metrics.revenue"));
    expect(statement()).toBe(
      "SELECT customers.region, value\nFROM metrics.revenue\nGROUP BY customers.region",
    );
    // Never contains a JOIN or aggregate emitted by the UI
    expect(statement()).not.toMatch(/\bJOIN\b/i);
    expect(statement()).not.toMatch(/\bSUM\s*\(/i);
  });

  it("never replaces a statement already written with a metric's query", async () => {
    render(
      <CanvasOnSql
        tables={[factTable]}
        metrics={[revenueMetric]}
        initial="SELECT amount FROM sales.orders"
      />,
    );
    dropMetric("revenue");
    expect(statement()).toBe("SELECT amount FROM sales.orders");
    expect(screen.getByTestId("join-canvas-edit-error")).toHaveTextContent(
      "A metric starts its own query: clear the SQL first.",
    );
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
  const joined =
    "SELECT * FROM sales.orders JOIN sales.customers ON orders.customer_id = customers.id";
  const crossed = "SELECT * FROM sales.orders CROSS JOIN sales.customers";
  const drawn = (withJoin: boolean): SqlCanvasModel => ({
    ...EMPTY_CANVAS,
    tables: [
      { alias: "orders", tableId: 1, group: 0, unjoined: !withJoin },
      { alias: "customers", tableId: 2, group: withJoin ? 0 : 1, unjoined: !withJoin },
    ],
    expressions: [],
    columns: [
      { alias: "orders", column: "customer_id" },
      { alias: "customers", column: "id" },
    ],
    joins: withJoin
      ? [
          {
            fromAlias: "orders",
            fromColumn: "customer_id",
            toAlias: "customers",
            toColumn: "id",
            approved: true,
            joined: "customers",
            type: "inner",
          },
        ]
      : [],
  });

  it("draws the one join the statement makes, and removing it is an edit of the statement", async () => {
    canvasApi.read.mockImplementation(async (sql: string) => drawn(sql === joined));
    canvasApi.edit.mockResolvedValueOnce({ sql: crossed, canvas: drawn(false) });
    render(<CanvasOnSql tables={[ordersT, customersT]} metrics={[]} initial={joined} />);
    const id = "orders__customer_id__customers__id";
    expect(await screen.findAllByTestId(`canvas-join-line-${id}`)).toHaveLength(1);
    fireEvent.click(screen.getByTestId(`canvas-join-remove-${id}`));
    await waitFor(() =>
      expect(screen.queryByTestId(`canvas-join-line-${id}`)).not.toBeInTheDocument(),
    );
    expect(canvasApi.edit).toHaveBeenCalledWith(joined, {
      op: "removeJoin",
      fromAlias: "orders",
      fromColumn: "customer_id",
      toAlias: "customers",
      toColumn: "id",
    });
    expect(screen.getByTestId("statement").textContent).toBe(crossed);
    canvasApi.read.mockImplementation(async (sql: string) => readMetric(sql));
    canvasApi.edit.mockImplementation(editMetric);
  });
});
