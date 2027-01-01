// Copyright (c) 2026 SimpleIsHard LLC
// Canary: 1b4dcd5c-5dfa-40e5-8c0f-f328affab44c
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-204: a table's approval flag on its form, and what the form says already covers it.

// Requirements: REQ-204, REQ-247

import { describe, it, expect, vi } from "vitest";
import { useState } from "react";
import userEvent from "@testing-library/user-event";
import { render, screen } from "../../../test-utils/render";
import { sourceOf } from "../../../test-utils/sourceForm";
import { TableEditForm } from "../TableEditForm";
import { QueryRead } from "../TableSectionsRead";
import { buildTableUpdateInput } from "../helpers";
import type { RegisteredTable, Source } from "../../../types/admin";
import { ApprovalHook } from "../../../hooks/admin.graphql";

// REQ-2469: a person whose rights open every page the links lead to.
vi.mock("../../../context/AuthContext", () => ({
  useAuth: () => ({ capabilities: ["chat", "query_development"] }),
}));

const LABEL = "Requires approval";

function makeTable(overrides: Partial<RegisteredTable> = {}): RegisteredTable {
  return {
    id: 1,
    version: 1,
    sourceId: "src",
    domainId: "dom",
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

const hook = (configured: boolean, coversAll: boolean) => ({
  request: { query: ApprovalHook },
  result: { data: { approvalHook: { configured, coversAll } } },
});

function renderForm(
  status: ReturnType<typeof hook>,
  { table = {}, source = {} }: { table?: Partial<RegisteredTable>; source?: Partial<Source> } = {},
) {
  const held: { table: RegisteredTable } = { table: makeTable(table) };
  function Form() {
    const [editing, setEditing] = useState<RegisteredTable | null>(held.table);
    held.table = editing!;
    return (
      <TableEditForm
        relationships={[]}
        section="query"
        onSectionChange={vi.fn()}
        savedProfilerId={null}
        domainChoices={[]}
        editingTable={editing!}
        savedTable={editing!}
        setEditingTable={setEditing}
        editingColumnTypes={{}}
        cacheTtlEdits={{}}
        setCacheTtlEdits={vi.fn()}
        sources={[sourceOf("postgresql", source)]}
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
  render(<Form />, { mocks: [status] });
  return held;
}

describe("TableEditForm: the approval flag (REQ-204)", () => {
  it("shows the stored flag and sends the one set", async () => {
    const held = renderForm(hook(true, false));
    const flag = screen.getByRole("checkbox", { name: LABEL });
    expect(flag).not.toBeChecked();
    await userEvent.click(flag);
    expect(screen.getByRole("checkbox", { name: LABEL })).toBeChecked();
    expect(buildTableUpdateInput(held.table)).toMatchObject({ approvalHook: true });
  });

  it("says when no approval hook is configured", async () => {
    renderForm(hook(false, false));
    expect(await screen.findByText(/No approval hook is configured/)).toBeInTheDocument();
    expect(screen.getByRole("checkbox", { name: LABEL })).toBeEnabled();
  });

  it("says when the hook's scope already covers every query", async () => {
    renderForm(hook(true, true));
    expect(await screen.findByText(/configured for every query/)).toBeInTheDocument();
    expect(screen.queryByText(/No approval hook is configured/)).toBeNull();
  });

  it("says when its source's flag already covers it", async () => {
    renderForm(hook(true, false), { source: { approvalHook: true } });
    expect(await screen.findByText(/Source src already requires approval/)).toBeInTheDocument();
  });

  it("says when it could not be told whether a hook is configured", async () => {
    renderForm({ ...hook(true, false), result: undefined, error: new Error("down") } as never);
    expect(await screen.findByText(/Could not check.*down/)).toBeInTheDocument();
  });

  it("is listed by the table's read view", () => {
    render(<QueryRead table={makeTable({ approvalHook: true })} />);
    expect(screen.getByTestId("table-read-approval-flag")).toHaveTextContent("Yes");
  });
});
