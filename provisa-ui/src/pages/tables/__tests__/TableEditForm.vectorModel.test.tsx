// Copyright (c) 2026 Kenneth Stott
// Canary: f281079f-1066-4d30-a025-01d9d251d384
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2000: the table editor of a Qdrant collection lets a vector column name the registered model
// it is an embedding of, chosen from the models of the vector's size, and saves it.

import { describe, it, expect, vi } from "vitest";
import { fireEvent, render, screen, waitFor, within } from "../../../test-utils/render";

vi.mock("../../../api/fakes", () => ({
  fetchFakeCatalog: vi.fn().mockResolvedValue({ kinds: [], methods: [] }),
  checkColumnFake: vi.fn(),
  proposeFakes: vi.fn(),
}));
// The refresh-policy banner's debounced preview (REQ-1143) has its own tests
// (useLivePolicyPreview.test.ts); here it answers nothing, so the banner keeps the persisted summary.
vi.mock("../../../hooks/useAdminQueries", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../hooks/useAdminQueries")>()),
  useRefreshPolicyPreview: () => async () => null,
}));
const useVectorModels = vi.fn();
vi.mock("../useVectorModels", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../useVectorModels")>()),
  useVectorModels: (...args: unknown[]) => useVectorModels(...args),
}));

import { TableEditForm } from "../TableEditForm";
import { buildTableUpdateInput } from "../helpers";
import type { RegisteredTable, Source, TableColumn } from "../../../types/admin";

function makeTable(overrides: Partial<RegisteredTable> = {}): RegisteredTable {
  return {
    id: 2,
    version: 1,
    sourceId: "vec",
    domainId: "sales",
    schemaName: "qdrant",
    tableName: "docs",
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
    productIds: [],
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

function column(columnName: string, path: string, extra: Partial<TableColumn> = {}): TableColumn {
  return {
    id: columnName.length,
    columnName,
    visibleTo: [],
    masks: [],
    alias: null,
    computedSqlAlias: columnName,
    computedGqlAlias: columnName,
    description: null,
    dataType: "text",
    nativeFilterType: null,
    isPrimaryKey: false,
    isForeignKey: false,
    isAlternateKey: false,
    scope: "domain",
    isImplicitMeasure: false,
    isImplicitDimension: false,
    path,
    ...extra,
  };
}

const COLUMNS = [
  column("title", "title"),
  column("embedding", "@vector", { dataType: "vector(384)" }),
  column("image", "@vector.image", { dataType: "vector(512)" }),
];

function renderForm(updateEditCol = vi.fn()) {
  render(
    <TableEditForm
      hidingOnly={false}
      savedProfilerId={null}
      domainChoices={[]}
      editingTable={makeTable({ columns: COLUMNS })}
      savedTable={makeTable({ columns: COLUMNS })}
      setEditingTable={vi.fn()}
      editingColumnTypes={{}}
      cacheTtlEdits={{}}
      setCacheTtlEdits={vi.fn()}
      sources={[{ id: "vec", type: "qdrant" } as unknown as Source]}
      roles={[]}
      dataProducts={[]}
      settings={null}
      saving={false}
      generateTableDescription={vi.fn()}
      generateColumnDescription={vi.fn()}
      cancelEditing={vi.fn()}
      handleSaveEdit={vi.fn()}
      updateEditCol={updateEditCol}
      relationships={[]}
    />,
  );
  return updateEditCol;
}

describe("TableEditForm on a Qdrant collection: a vector's model (REQ-2000)", () => {
  it("offers each vector the models of its size, and nothing for any other column", () => {
    useVectorModels.mockReturnValue({ "": ["minilm"], image: [] });
    const updateEditCol = renderForm();
    fireEvent.click(screen.getByTestId("table-section-columns"));
    // The Columns section asks for the models it offers.
    expect(useVectorModels).toHaveBeenLastCalledWith("vec", "docs", true);
    // One editor for the vectors, above the column tabs.
    expect(screen.getByTestId("register-table-vector-models")).toBeInTheDocument();
    expect(screen.queryByTestId("vector-model-title")).toBeNull();
    expect(screen.queryByTestId("vector-model-none-title")).toBeNull();
    expect(screen.getByTestId("vector-model-none-image")).toBeInTheDocument();
    const input = screen.getByTestId("vector-model-embedding");
    fireEvent.click(input);
    const listbox = document.getElementById(input.getAttribute("aria-controls") as string);
    fireEvent.click(within(listbox as HTMLElement).getByRole("option", { hidden: true }));
    expect(updateEditCol).toHaveBeenCalledWith(1, "embeddingModel", "minilm");
  });

  it("saves a named model as an embedding of it, and a cleared one as none", () => {
    const saved = (embeddingModel: string | null) =>
      (
        buildTableUpdateInput(
          makeTable({ columns: [column("embedding", "@vector", { embeddingModel })] }),
        ).columns as Record<string, unknown>[]
      )[0];
    expect(saved("minilm")).toMatchObject({ embedding: true, embeddingModel: "minilm" });
    expect(saved("")).toMatchObject({ embedding: false, embeddingModel: null });
  });

  it("offers no Replicate choice on a live-only kind's table", async () => {
    useVectorModels.mockReturnValue({});
    const asked = vi.spyOn(globalThis, "fetch").mockImplementation(async (url) => {
      const kind = decodeURIComponent(String(url).split("/admin/source-kinds/")[1]);
      return new Response(
        JSON.stringify({
          cache_ttl_required: false,
          sentinel_path: false,
          tables_land: false,
          live_only: kind === "qdrant",
        }),
      );
    });
    renderForm();
    fireEvent.click(screen.getByTestId("table-section-load"));
    await waitFor(() => expect(asked).toHaveBeenCalled());
    await waitFor(() => expect(screen.queryByTestId("table-replicate-select")).toBeNull());
    expect(screen.getByTestId("load-management-panel")).toBeInTheDocument();
    asked.mockRestore();
  });
});
