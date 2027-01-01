// Copyright (c) 2026 Kenneth Stott
// Canary: 7b2e9f04-6c1d-4a53-8e7f-0d4a9c61b3e8
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1958: the table editor opens for a registrar who is not shown a column's grant lists and
// mask (no view_governance; the server answers them null). The form then carries no governance
// column, and its save names none of those fields, so the store keeps what it holds. A caller
// who is shown them edits and saves them as before.

import { describe, it, expect, vi } from "vitest";
import { fireEvent, render, screen } from "../../../test-utils/render";
import "../../../i18n";
import en from "../../../i18n/locales/en/tableEditForm.json";

const api = vi.hoisted(() => ({
  fetchFakeCatalog: vi.fn(),
  checkColumnFake: vi.fn(),
  proposeFakes: vi.fn(),
}));
vi.mock("../../../api/fakes", () => api);

import { TableEditForm } from "../TableEditForm";
import { buildTableUpdateInput } from "../helpers";
import type { RegisteredTable, Source, TableColumn } from "../../../types/admin";

function makeTable(overrides: Partial<RegisteredTable> = {}): RegisteredTable {
  return {
    id: 2,
    version: 1,
    sourceId: "wh",
    domainId: "sales",
    schemaName: "quality",
    tableName: "orders_scans",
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

function renderForm(table: RegisteredTable, sources: Source[], updateEditCol = vi.fn()) {
  render(
    <TableEditForm
      // What this file tests is on the columns section.
      relationships={[]}
      section="columns"
      onSectionChange={vi.fn()}
      savedProfilerId={null}
      domainChoices={[]}
      editingTable={table}
      savedTable={table}
      setEditingTable={vi.fn()}
      editingColumnTypes={{}}
      cacheTtlEdits={{}}
      setCacheTtlEdits={vi.fn()}
      sources={sources}
      roles={[]}
      dataProducts={[]}
      settings={null}
      saving={false}
      generateTableDescription={vi.fn()}
      generateColumnDescription={vi.fn()}
      cancelEditing={vi.fn()}
      handleSaveEdit={vi.fn()}
      updateEditCol={updateEditCol}
    />,
  );
}

const SOURCE = { id: "wh", type: "postgresql" } as unknown as Source;

const EMAIL = {
  id: 1,
  columnName: "email",
  visibleTo: [],
  masks: [],
  alias: null,
  computedSqlAlias: "email",
  computedGqlAlias: "email",
  description: null,
  dataType: "varchar",
  nativeFilterType: null,
  isPrimaryKey: false,
  isForeignKey: false,
  isAlternateKey: false,
  scope: "domain",
  isImplicitMeasure: false,
  isImplicitDimension: false,
} satisfies TableColumn;

const H = en.tableEditForm;
const GOVERNANCE_HEADERS = [H.visibleToHeader, H.maskingHeader];
const GOVERNANCE_KEYS = ["masks"];

const SHOWN = {
  ...EMAIL,
  visibleTo: ["analyst"],
  masks: [
    { to: ["auditor"], mask: null },
    { to: ["*"], mask: { type: "constant", value: "***" } },
  ],
} as TableColumn;

// What the server answers a caller without view_governance: null lists, null mask.
const WITHHELD = {
  ...EMAIL,
  visibleTo: null,
  masks: null,
} as unknown as TableColumn;

describe("the table editor for a caller who is shown governance", () => {
  it("has the grant-list and mask columns", () => {
    renderForm(makeTable({ columns: [SHOWN] }), [SOURCE]);
    // Grants and masks are the Access tab of the column editor.
    fireEvent.click(screen.getByTestId("column-tab-access"));
    for (const header of GOVERNANCE_HEADERS) {
      expect(screen.getByRole("columnheader", { name: header })).toBeInTheDocument();
    }
  });

  it("says which rules a materialized view's column was given, and whose they are (REQ-1922)", () => {
    const copied = {
      ...SHOWN,
      masksCopiedFrom: ["public.customers.email", "public.leads.mail"],
      readersCopiedFrom: ["public.leads.mail"],
    };
    const own = {
      ...SHOWN,
      id: 2,
      columnName: "region",
      masksCopiedFrom: [],
      readersCopiedFrom: [],
    };
    renderForm(makeTable({ columns: [copied, own] }), [SOURCE]);
    fireEvent.click(screen.getByTestId("column-tab-access"));
    expect(screen.getByTestId("copied-masks-email")).toHaveTextContent(
      "Masks copied from public.customers.email, public.leads.mail. They are now the view's own: its owner can change them.",
    );
    expect(screen.getByTestId("copied-readers-email")).toHaveTextContent(
      "Restriction copied from public.leads.mail.",
    );
    expect(screen.queryByTestId("copied-masks-region")).not.toBeInTheDocument();
    expect(screen.queryByTestId("copied-readers-region")).not.toBeInTheDocument();
  });

  it("saves the grant lists and mask it holds", () => {
    const input = buildTableUpdateInput(makeTable({ columns: [SHOWN] }));
    const [column] = input.columns as Record<string, unknown>[];
    expect(column).toMatchObject({
      name: "email",
      visibleTo: ["analyst"],
      masks: [
        { to: ["auditor"], mask: null },
        { to: ["*"], mask: { type: "constant", value: "***" } },
      ],
    });
  });
});

describe("the table editor for a caller who is not shown governance", () => {
  it("opens, without the grant-list and mask columns", () => {
    renderForm(makeTable({ columns: [WITHHELD] }), [SOURCE]);
    for (const header of GOVERNANCE_HEADERS) {
      expect(screen.queryByRole("columnheader", { name: header })).not.toBeInTheDocument();
    }
    // The Access tab is not offered at all; the rest of the column editor is there.
    expect(screen.queryByTestId("column-tab-access")).not.toBeInTheDocument();
    expect(screen.getByRole("columnheader", { name: H.descriptionHeader })).toBeInTheDocument();
    fireEvent.click(screen.getByTestId("column-tab-type"));
    expect(screen.getByRole("columnheader", { name: H.scopeHeader })).toBeInTheDocument();
  });

  it("saves a column without naming a grant list or mask", () => {
    const input = buildTableUpdateInput(makeTable({ columns: [WITHHELD] }));
    const [column] = input.columns as Record<string, unknown>[];
    // The input type requires visibleTo; an empty list is "not set by this save", which the
    // server fills from the store. Nothing else of governance is in the payload at all.
    expect(column.visibleTo).toEqual([]);
    for (const key of GOVERNANCE_KEYS) {
      expect(column).not.toHaveProperty(key);
    }
    expect(column.name).toBe("email");
    expect(column.scope).toBe("domain");
  });
});
