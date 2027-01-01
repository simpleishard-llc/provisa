// Copyright (c) 2026 Kenneth Stott
// Canary: 5798ef89-540a-4c7d-863b-a581def94b28
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2367: the Metrics page holds 10,000 metrics and draws one page of rows; its filter and sort
// run over all of them.

import { noMetricLinks } from "../../test-utils/metricLinks";
import { describe, it, expect, vi } from "vitest";
import { writeFileSync } from "node:fs";
import { resolve } from "node:path";
import { fireEvent, render, screen } from "../../test-utils/render";
import type { Metric, RegisteredTable, TableColumn } from "../../types/admin";

function makeCol(columnName: string, id: number): TableColumn {
  return {
    id,
    columnName,
    computedSqlAlias: columnName,
    computedGqlAlias: columnName,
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
  } as TableColumn;
}

function makeTable(overrides: Partial<RegisteredTable>): RegisteredTable {
  return {
    id: 1,
    sourceId: "src1",
    domainId: "sales",
    schemaName: "public",
    tableName: "orders",
    alias: null,
    description: null,
    cacheTtl: null,
    replicate: null,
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
    apiEndpoint: null,
    viewSql: null,
    materialize: false,
    mvRefreshInterval: 0,
    mvDebounceQuiet: 0,
    mvDebounceMaxDelay: 5,
    pushDebounceQuiet: 0,
    pushDebounceMaxDelay: 5,
    mvConsistency: "shared",
    mvPreprocess: null,
    businessKey: [],
    validTime: null,
    recordedTime: null,
    mvPersist: "replace",
    mvPrimaryKey: [],
    mvIncremental: false,
    mvCalendar: null,
    mvGrain: null,
    mvAllowedLateness: 0,
    mvExpectedEvents: null,
    mvBusinessDayGrain: false,
    productId: null, // REQ-1634
    enableAggregates: false,
    enableGroupBy: false,
    approvalHook: false,
    canDeployToDb: false,
    writeOps: ["delete", "insert", "update"],
    live: null,
    uniqueConstraints: [],
    modelingRole: null,
    viewMetrics: null,
    ...overrides,
  } as RegisteredTable;
}

const COUNT = 10_000;
const METRICS: Metric[] = Array.from({ length: COUNT }, (_, i) => ({
  name: `metric_${String(i).padStart(5, "0")}`,
  expression: "SUM(orders.amount)",
  datatype: "numeric",
  description: `metric number ${i}`,
  aiContext: null,
  visibleTo: ["*"],
  fromFact: "orders",
  term: null,
  dimensions: [],
  domains: ["sales"],
  owners: [],
  public: false,
  ...noMetricLinks("SUM(orders.amount)"),
}));

const TABLES: RegisteredTable[] = [
  makeTable({
    id: 1,
    tableName: "orders",
    modelingRole: "fact",
    columns: [makeCol("amount", 1)],
  }),
];

vi.mock("../../context/AuthContext", () => ({
  useAuth: () => ({ role: { id: "analyst" }, domainAccess: ["*"], capabilities: [] }),
}));

vi.mock("../../hooks/useAdminQueries", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../hooks/useAdminQueries")>()),
  useMetrics: () => ({ metrics: METRICS, loading: false, error: undefined, refetch: vi.fn() }),
  useTables: () => ({ tables: TABLES, loading: false, error: undefined, refetch: vi.fn() }),
  useUpsertMetric: () => ({ upsertMetric: vi.fn(), loading: false }),
  useDeleteMetric: () => ({ deleteMetric: vi.fn(), loading: false }),
}));

vi.mock("../../api/glossary", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../api/glossary")>()),
  listGlossaryTerms: vi.fn(async () => []),
}));

import { MetricsPage } from "../MetricsPage";

const rows = () => document.querySelectorAll("tbody tr.list-row");

describe("REQ-2367 MetricsPage with 10,000 metrics", () => {
  it("draws at most one page of rows", () => {
    render(<MetricsPage />);
    expect(rows().length).toBeGreaterThan(0);
    expect(rows().length).toBeLessThanOrEqual(50);
  });

  it("its filter finds a metric on a later page", () => {
    render(<MetricsPage />);
    expect(screen.queryByTestId("metrics-row-metric_09999")).toBeNull();
    fireEvent.change(screen.getByTestId("metrics-filter"), { target: { value: "metric_09999" } });
    expect(screen.getByTestId("metrics-row-metric_09999")).toBeInTheDocument();
  });

  it("its sort orders across pages", () => {
    render(<MetricsPage />);
    fireEvent.click(screen.getByTestId("metrics-sort-name"));
    fireEvent.click(screen.getByTestId("metrics-sort-name"));
    expect(rows()[0]).toHaveAttribute("data-testid", "metrics-row-metric_09999");
    expect(rows().length).toBeLessThanOrEqual(50);
  });

  it("timing: first render, sort and filter (LIST_SCALE_REPORT=<label> writes the row)", () => {
    const t0 = performance.now();
    render(<MetricsPage />);
    const first = Math.round(performance.now() - t0);
    const drawn = rows().length;
    const t1 = performance.now();
    fireEvent.click(screen.getByTestId("metrics-sort-name"));
    const sort = Math.round(performance.now() - t1);
    const t2 = performance.now();
    fireEvent.change(screen.getByTestId("metrics-filter"), { target: { value: "metric_09999" } });
    const filter = Math.round(performance.now() - t2);
    const label = process.env.LIST_SCALE_REPORT;
    if (label) {
      writeFileSync(
        resolve(process.cwd(), "..", ".render-harness", `list-scale-${label}-metrics.md`),
        `| Metrics page, 10,000 metrics | ${drawn} | ${first} | ${sort} | ${filter} |\n`,
      );
    }
  });
});
