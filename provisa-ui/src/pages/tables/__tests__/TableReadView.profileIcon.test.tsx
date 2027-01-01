// Copyright (c) 2026 Kenneth Stott
// Canary: 6ae7c922-00dc-4006-bbc4-4f0a309b6aeb
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// The header's profile icon samples the table and opens Quality, where the profile table is.

import { useState } from "react";
import { describe, it, expect, vi } from "vitest";
// REQ-2277 rule 6: names link to their panels for a viewer who opens them (EntityLink).
vi.mock("../../../context/AuthContext", () => ({
  useAuth: () => ({
    capabilities: ["access_config", "org_settings", "source_registration", "table_registration"],
  }),
}));
import { fireEvent, render, screen, within } from "../../../test-utils/render";
vi.mock("../TableClassTerm", () => ({ TableClassTerm: () => <span>class term</span> }));
const keepFavorite = vi.hoisted(() => vi.fn(async (label: string) => ({ label })));
vi.mock("../../../hooks/useFavorites", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../hooks/useFavorites")>()),
  keepFavorite,
  useFavorites: () => ({ favorites: [], error: "" }),
}));

import { TableReadView } from "../TableReadView";
import type { RegisteredTable } from "../../../types/admin";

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

const PROFILE = {
  columns: ["id", "name"],
  rows: [
    [1, "a"],
    [2, null],
  ],
  rowCount: 2,
};

function Harness({
  initial = {},
  viewsOnly = false,
  withdrawn = false,
}: {
  initial?: Record<number, unknown>;
  viewsOnly?: boolean;
  withdrawn?: boolean;
}) {
  const [profiles, setProfiles] = useState<Record<number, unknown>>(initial);
  const table = makeTable({ id: 7, sourceId: "pg", withdrawn });
  return (
    <TableReadView
      t={table}
      hidingOnly={false}
      dataProducts={[]}
      navigate={vi.fn()}
      viewsOnly={viewsOnly}
      deploying={{}}
      setDeploying={vi.fn()}
      deployMsg={{}}
      setDeployMsg={vi.fn()}
      tableProfiles={profiles as never}
      deployViewToDb={vi.fn()}
      reload={vi.fn()}
      startEditing={vi.fn()}
      handleDelete={vi.fn()}
      onWithdraw={vi.fn()}
      onPutBack={vi.fn()}
      putBackRegions={null}
      handleProfile={() => setProfiles((p) => ({ ...p, 7: PROFILE }))}
      onPreview={vi.fn()}
      relationships={[]}
      actingRole={null}
      roles={[]}
    />
  );
}

describe("the header's star (REQ-2425)", () => {
  it("keeps a view by its id", () => {
    render(<Harness viewsOnly />);
    fireEvent.click(screen.getByTestId("table-read-view-favorite"));
    expect(keepFavorite).toHaveBeenCalledWith("orders", { kind: "view", objectId: "7" });
  });

  it.each([
    ["on the Tables page", {}],
    ["on a withdrawn view", { viewsOnly: true, withdrawn: true }],
  ])("is not there %s", (_, props) => {
    render(<Harness {...props} />);
    expect(screen.queryByTestId("table-read-view-favorite")).toBeNull();
  });
});

describe("the header's profile icon", () => {
  it("runs the profile and opens Quality with the profile table", () => {
    render(<Harness />);
    expect(screen.getByTestId("table-section-identity-panel")).toBeInTheDocument();
    fireEvent.click(screen.getByTestId("table-read-view-profile"));
    expect(screen.getByTestId("table-section-quality")).toHaveAttribute("aria-selected", "true");
    const result = screen.getByTestId("table-read-view-profile-result");
    expect(within(result).getByText("Profile: 2 sampled rows")).toBeInTheDocument();
    for (const h of ["Column", "Nulls", "Blanks", "Distinct", "Min", "Max", "Mean", "Top values"])
      expect(within(result).getByText(h)).toBeInTheDocument();
  });

  it("shows the run's progress on Quality at once", () => {
    render(<Harness initial={{ 7: "loading" }} />);
    fireEvent.click(screen.getByTestId("table-section-quality"));
    expect(screen.getByTestId("table-read-view-profiling")).toBeInTheDocument();
  });

  it("opens a profile already taken on Quality without hiding it", () => {
    render(<Harness initial={{ 7: PROFILE }} />);
    expect(screen.queryByTestId("table-read-view-profile-result")).not.toBeInTheDocument();
    fireEvent.click(screen.getByTestId("table-read-view-profile"));
    expect(screen.getByTestId("table-section-quality")).toHaveAttribute("aria-selected", "true");
    expect(screen.getByTestId("table-read-view-profile-result")).toBeInTheDocument();
  });
});
