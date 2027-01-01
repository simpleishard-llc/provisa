// Copyright (c) 2026 Kenneth Stott
// Canary: 9e99076c-e8fb-4e48-baae-f67da7a4c7d0
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-879: consistency is NOT a per-MV choice — it follows the deployment's materialization store.
// The form no longer renders a selector; instead it warns only when the resolved store is
// instance-local (a per-instance copy that diverges across instances behind a load balancer).

import { describe, it, expect, vi } from "vitest";
import type { MockedResponse } from "@apollo/client/testing";
import { render, screen } from "../../../test-utils/render";

// vmThreads shares the module registry across test files, so a neighbor's partial
// vi.mock("../../../api/admin") (e.g. table-description-autofill's) can leak in and drop
// fetchIrTypes, which TableEditForm calls on mount. Declare a complete pass-through mock so
// this file always sees the real api/admin exports regardless of run order.
vi.mock("../../../api/admin", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../api/admin")>()),
}));

import { TableEditForm } from "../TableEditForm";
import { MaterializeStoreInfo as MATERIALIZE_STORE_INFO_QUERY } from "../../../hooks/admin.graphql";
import type { RegisteredTable } from "../../../types/admin";

// Drive useMaterializeStoreInfo through the REAL Apollo hook via a MockedProvider result rather than
// mocking the hook module. A module mock (vi.mock) is not leak-immune under `pool: 'vmThreads'` +
// `fileParallelism: false`: a sibling test file that renders TableEditForm loads MaterializedViewPanels
// into the shared VM module cache with the real hook already bound, so this file's vi.mock cannot
// re-bind it and the warning silently never renders. Feeding the query result exercises the real code
// path end-to-end and is order-independent.
function storeMock(instanceLocalStore: boolean | null): MockedResponse {
  return {
    request: { query: MATERIALIZE_STORE_INFO_QUERY },
    result: {
      data: {
        materializeStoreInfo:
          instanceLocalStore === null
            ? null
            : {
                __typename: "MaterializeStoreInfo",
                engineName: "duckdb",
                storeRef: instanceLocalStore ? "duckdb:///x.duckdb" : "postgresql://h/db",
                mvCount: 0,
                instanceLocalStore,
              },
      },
    },
    // cache-and-network refetches; supply the value for every re-request in a render.
    maxUsageCount: Number.POSITIVE_INFINITY,
  };
}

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

function formEl(table: RegisteredTable) {
  return (
    <TableEditForm
      // What this file tests is on the load section.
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
    />
  );
}

describe("TableEditForm — MV store consistency (REQ-879)", () => {
  it("no longer renders a consistency selector", () => {
    render(formEl(makeTable()), { mocks: [storeMock(null)] });
    expect(screen.queryByTestId("mv-consistency")).toBeNull();
  });

  it("shows no local-store warning when store info is unresolved", () => {
    render(formEl(makeTable()), { mocks: [storeMock(null)] });
    expect(screen.queryByTestId("mv-local-store-warning")).toBeNull();
  });

  it("warns when the resolved materialization store is instance-local", async () => {
    render(formEl(makeTable()), { mocks: [storeMock(true)] });
    expect(await screen.findByTestId("mv-local-store-warning")).toBeInTheDocument();
  });

  it("does not warn when the resolved store is shared", () => {
    render(formEl(makeTable()), { mocks: [storeMock(false)] });
    expect(screen.queryByTestId("mv-local-store-warning")).toBeNull();
  });

  it("hides MV controls entirely when the table is not materialized", () => {
    render(formEl(makeTable({ materialize: false })), { mocks: [storeMock(null)] });
    expect(screen.queryByTestId("mv-persist")).toBeNull();
  });
});
