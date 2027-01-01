// Copyright (c) 2026 Kenneth Stott
// Canary: 1e7b3d94-0a56-4c82-9f6d-5b2a8e4c7d30
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1958/REQ-1134: a caller without view_governance is answered null grant lists and mask
// settings. The read view says they are not shown -- never "all" or "none". The editor is offered
// either way: without them it shows no governance column and its save names none.

import { describe, it, expect, vi } from "vitest";
// REQ-2365: the org's default read roles, which a role list equal to shows nothing.
vi.mock("../../../hooks/useDefaultReadRoles", () => ({
  useDefaultReadRoles: () => ["viewer"],
  forgetDefaultReadRoles: () => undefined,
}));
// A grant cell's role names link to their roles (EntityLink, REQ-2277 rule 6).
vi.mock("../../../context/AuthContext", () => ({
  useAuth: () => ({ capabilities: ["access_config"] }),
}));
import { fireEvent, render, screen } from "../../../test-utils/render";
import "../../../i18n";
import { TableReadView } from "../TableReadView";
import type { RegisteredTable, TableColumn } from "../../../types/admin";

function makeTable(overrides: Partial<RegisteredTable> = {}): RegisteredTable {
  return {
    id: 2,
    version: 1,
    sourceId: "wh",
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

function column(name: string, grants: Partial<TableColumn>): TableColumn {
  return {
    id: 1,
    columnName: name,
    visibleTo: [],
    masks: [],
    alias: null,
    computedSqlAlias: name,
    computedGqlAlias: name,
    description: null,
    ...grants,
  } as TableColumn;
}

function renderView(table: RegisteredTable, startEditing = vi.fn()) {
  render(
    <TableReadView
      // What this file tests is on the columns section.
      relationships={[]}
      actingRole={null}
      roles={[]}
      section="columns"
      onSectionChange={vi.fn()}
      t={table}
      dataProducts={[]}
      navigate={vi.fn()}
      viewsOnly={false}
      deploying={{}}
      setDeploying={vi.fn()}
      deployMsg={{}}
      setDeployMsg={vi.fn()}
      tableProfiles={{}}
      deployViewToDb={vi.fn()}
      reload={vi.fn()}
      startEditing={startEditing}
      handleDelete={vi.fn()}
      onWithdraw={vi.fn()}
      onPutBack={vi.fn()}
      putBackRegions={null}
      handleProfile={vi.fn()}
      onPreview={vi.fn()}
    />,
  );
  return startEditing;
}

describe("TableReadView with grant lists withheld (REQ-1958)", () => {
  const withheld = makeTable({
    columns: [column("id", { visibleTo: null, masks: null })],
  });

  it("says the grants are not shown, never 'all' or 'none'", () => {
    renderView(withheld);
    // Grants and masks are the Access tab of the columns table.
    fireEvent.click(screen.getByTestId("column-tab-access"));
    expect(screen.getByTestId("grants-not-shown")).toHaveTextContent("not shown");
    expect(screen.getAllByText("not shown")).toHaveLength(2); // visible to, mask
    expect(screen.queryByText("all")).not.toBeInTheDocument();
    expect(screen.queryByText("none")).not.toBeInTheDocument();
  });

  it("offers the editor all the same", () => {
    // The form opens without the governance columns and its save names none of them
    // (TableEditForm.governance.test.tsx), so nothing the caller cannot see is overwritten.
    const startEditing = renderView(withheld);
    const edit = screen.getByTestId("table-read-view-edit");
    expect(edit).not.toBeDisabled();
    edit.click();
    expect(startEditing).toHaveBeenCalledTimes(1);
  });
});

describe("TableReadView with grant lists shown", () => {
  const shown = makeTable({
    columns: [column("id", { visibleTo: ["analyst"], masks: [] })],
  });

  it("shows them and offers the editor", () => {
    const startEditing = renderView(shown);
    fireEvent.click(screen.getByTestId("column-tab-access"));
    expect(screen.getByText("analyst")).toBeInTheDocument();
    expect(screen.queryByTestId("grants-not-shown")).not.toBeInTheDocument();
    const edit = screen.getByTestId("table-read-view-edit");
    expect(edit).not.toBeDisabled();
    edit.click();
    expect(startEditing).toHaveBeenCalledTimes(1);
  });
});

import { governanceWithheld, shownGrants } from "../helpers";

describe("grant lists withheld from a caller", () => {
  it("an empty list is a grant list; null is withheld", () => {
    expect(governanceWithheld({ columns: [{ visibleTo: [] }] })).toBe(false);
    expect(governanceWithheld({ columns: [{ visibleTo: null }] })).toBe(true);
    expect(governanceWithheld({ columns: [] })).toBe(false);
  });

  it("a withheld list is never turned into a value to save", () => {
    expect(shownGrants(["analyst"])).toEqual(["analyst"]);
    expect(shownGrants([])).toEqual([]);
    expect(() => shownGrants(null)).toThrow(/withheld/);
  });
});
