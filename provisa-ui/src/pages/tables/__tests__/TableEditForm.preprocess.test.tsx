// Copyright (c) 2026 Kenneth Stott
// Canary: 6d2a8f14-90c7-4e35-b1a8-3f5c7e9d0a42
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1165: the preflight-check editor renders for a materialized view and stages
// its Python source through the shared setEditingTable save path.

import { describe, it, expect, vi } from "vitest";
import { render, screen, fireEvent } from "../../../test-utils/render";

// vmThreads shares the module registry across test files, so a neighbor's partial
// vi.mock("../../../api/admin") (e.g. table-description-autofill's) can leak in and drop
// fetchIrTypes, which TableEditForm calls on mount. Declare a complete pass-through mock so
// this file always sees the real api/admin exports regardless of run order.
vi.mock("../../../api/admin", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../api/admin")>()),
}));

import { TableEditForm } from "../TableEditForm";
import type { RegisteredTable } from "../../../types/admin";
import i18n from "../../../i18n";

const t = i18n.getFixedT("en");

function makeTable(overrides: Partial<RegisteredTable> = {}): RegisteredTable {
  return {
    id: 1,
    version: 1,
    sourceId: "src",
    domainId: "dom",
    schemaName: "public",
    tableName: "orders_view",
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
    viewSql: "SELECT 1",
    dqContract: null,
    materialize: true,
    mvRefreshInterval: 300,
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
    ...overrides,
  };
}

function renderForm(table: RegisteredTable, setEditingTable = vi.fn()) {
  render(
    <TableEditForm
      // What this file tests is on the load section.
      relationships={[]}
      section="load"
      onSectionChange={vi.fn()}
      savedProfilerId={null}
      domainChoices={[]}
      editingTable={table}
      // Saved before any history was declared: what this file stages is still open to change.
      savedTable={{ ...table, businessKey: [], validTime: null, recordedTime: null }}
      setEditingTable={setEditingTable}
      editingColumnTypes={{}}
      cacheTtlEdits={{}}
      setCacheTtlEdits={vi.fn()}
      sources={[]}
      roles={[]}
      dataProducts={[]}
      settings={null}
      saving={false}
      generateTableDescription={vi.fn()}
      generateColumnDescription={vi.fn()}
      cancelEditing={vi.fn()}
      handleSaveEdit={vi.fn()}
      updateEditCol={vi.fn()}
    />,
  );
  return setEditingTable;
}

describe("TableEditForm — MV preflight check (REQ-1165)", () => {
  it("renders the editor with the current check source for a materialized view", () => {
    const src = "def preflight(streams, ctx):\n    return ctx.ok()";
    renderForm(makeTable({ mvPreprocess: src }));
    const box = screen.getByRole("textbox", {
      name: t("tableEditForm.preprocessAria"),
    }) as HTMLTextAreaElement;
    expect(box).toBeTruthy();
    expect(box.value).toBe(src);
  });

  it("stages the edited hook source through setEditingTable", () => {
    const setEditingTable = renderForm(makeTable());
    const box = screen.getByRole("textbox", {
      name: t("tableEditForm.preprocessAria"),
    });
    fireEvent.change(box, {
      target: { value: "def preprocess(rows, ctx):\n    return []" },
    });
    expect(setEditingTable).toHaveBeenCalledWith(
      expect.objectContaining({
        mvPreprocess: "def preprocess(rows, ctx):\n    return []",
      }),
    );
  });

  it("clears the hook to null when emptied", () => {
    const setEditingTable = renderForm(
      makeTable({ mvPreprocess: "def preprocess(rows, ctx):\n    return rows" }),
    );
    const box = screen.getByRole("textbox", {
      name: t("tableEditForm.preprocessAria"),
    });
    fireEvent.change(box, { target: { value: "" } });
    expect(setEditingTable).toHaveBeenCalledWith(expect.objectContaining({ mvPreprocess: null }));
  });

  it("hides the editor when the table is not materialized", () => {
    renderForm(makeTable({ materialize: false }));
    expect(screen.queryByRole("textbox", { name: t("tableEditForm.preprocessAria") })).toBeNull();
  });
});

describe("TableEditForm — a view with history declares its three columns (REQ-2109)", () => {
  it("offers the valid-time and recorded-time fields beside the business key", () => {
    renderForm(makeTable({ businessKey: ["id"], validTime: "booked_at", recordedTime: "ts" }));
    expect(screen.getByTestId("business-key")).toBeInTheDocument();
    expect(screen.getByTestId("valid-time")).toBeInTheDocument();
    expect(screen.getByTestId("recorded-time")).toBeInTheDocument();
  });

  it("is not offered for a view that keeps no history", () => {
    renderForm(makeTable());
    expect(screen.queryByTestId("recorded-time")).toBeNull();
  });
});
