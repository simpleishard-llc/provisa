// Copyright (c) 2026 Kenneth Stott
// Canary: 941d94e4-4356-46e7-9fe7-4d160692dce7
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2516: the form says before the save that a materialized view it would save becomes a request,
// as the server decides it for the view the form holds.

import { beforeEach, describe, it, expect, vi } from "vitest";
import { render, screen, waitFor } from "../../../test-utils/render";

vi.mock("../../../api/admin", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../api/admin")>()),
}));

import { TableEditForm } from "../TableEditForm";
import type { RegisteredTable } from "../../../types/admin";
import { MaterializeViewBecomesRequest } from "../../../hooks/admin.graphql";

const asked = vi.fn();
const becomesRequest = (answer: boolean) => ({
  request: {
    query: MaterializeViewBecomesRequest,
    variables: (v: Record<string, unknown>) => {
      asked(v);
      return true;
    },
  },
  maxUsageCount: Number.POSITIVE_INFINITY,
  result: { data: { materializeViewBecomesRequest: answer } },
});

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
    rowMaterialize: false,
    ...overrides,
  };
}

function renderForm(table: RegisteredTable, answer: boolean) {
  render(
    <TableEditForm
      relationships={[]}
      section="load"
      onSectionChange={vi.fn()}
      savedProfilerId={null}
      domainChoices={[]}
      editingTable={table}
      savedTable={table}
      setEditingTable={vi.fn()}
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
    { mocks: [becomesRequest(answer)] },
  );
}

describe("TableEditForm: a materialized view that becomes a request (REQ-2516)", () => {
  beforeEach(() => asked.mockClear());

  it("says so before the save, having asked about the view it holds", async () => {
    renderForm(makeTable(), true);
    expect(await screen.findByTestId("materialize-request-notice")).toHaveTextContent(
      /Saving sends a request/,
    );
    expect(asked).toHaveBeenCalledWith(
      expect.objectContaining({ domainId: "dom", viewSql: "SELECT 1", tableId: 1 }),
    );
  });

  it("says nothing to a caller whose save is done at once", async () => {
    renderForm(makeTable(), false);
    await waitFor(() => expect(asked).toHaveBeenCalled());
    expect(screen.queryByTestId("materialize-request-notice")).toBeNull();
  });

  it("asks nothing for a plain view", () => {
    renderForm(makeTable({ materialize: false }), true);
    expect(asked).not.toHaveBeenCalled();
    expect(screen.queryByTestId("materialize-request-notice")).toBeNull();
  });
});
