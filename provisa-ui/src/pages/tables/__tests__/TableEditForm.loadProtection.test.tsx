// Copyright (c) 2026 Kenneth Stott
// Canary: 8f4c2a91-b3d7-4e16-9a05-6d7b1c4f2e69
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1141/1143: the load-protection controls (load_protected + off-peak window) and the
// server-derived refresh-policy summary banner (with misconfiguration warning) render.

import { describe, it, expect, vi } from "vitest";
import { render, screen, fireEvent, within } from "../../../test-utils/render";

// vmThreads shares the module registry across test files, so a neighbor's partial
// vi.mock("../../../api/admin") (e.g. table-description-autofill's) can leak in and drop
// fetchIrTypes, which TableEditForm calls on mount. Declare a complete pass-through mock so
// this file always sees the real api/admin exports regardless of run order.
vi.mock("../../../api/admin", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../api/admin")>()),
}));

import { TableEditForm } from "../TableEditForm";
import type { RegisteredTable, Source } from "../../../types/admin";
import i18n from "../../../i18n";

const t = i18n.getFixedT("en");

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

function renderForm(table: RegisteredTable, setEditingTable = vi.fn(), sources: Source[] = []) {
  render(
    <TableEditForm
      // What this file tests is on the load section.
      relationships={[]}
      section="load"
      onSectionChange={vi.fn()}
      savedProfilerId={null}
      domainChoices={[]}
      editingTable={table}
      savedTable={table}
      setEditingTable={setEditingTable}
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
      updateEditCol={vi.fn()}
    />,
  );
  return setEditingTable;
}

describe("TableEditForm — load protection + refresh-policy summary (REQ-1141/1143)", () => {
  it("does not render the summary banner when none is provided", () => {
    renderForm(makeTable());
    expect(screen.queryByTestId("refresh-policy-summary")).toBeNull();
  });

  it("renders the scheduled-snapshot summary text", () => {
    renderForm(
      makeTable({
        refreshPolicySummary: {
          text: "Scheduled snapshot — refreshed during 01:00–03:00 UTC; queries never touch the source.",
          serving: "scheduled",
          warning: null,
        },
      }),
    );
    const banner = screen.getByTestId("refresh-policy-summary");
    expect(within(banner).getByText(/Scheduled snapshot/)).toBeTruthy();
    expect(within(banner).getByText(/queries never touch the source/)).toBeTruthy();
  });

  it("surfaces a misconfiguration warning when present", () => {
    renderForm(
      makeTable({
        refreshPolicySummary: {
          text: "Live — reached directly, always fresh.",
          serving: "live",
          warning: "This setting has no effect on this engine: the source is served live.",
        },
      }),
    );
    const banner = screen.getByTestId("refresh-policy-summary");
    expect(within(banner).getByText(/has no effect on this engine/)).toBeTruthy();
  });

  it("stages an off-peak window edit through the time widgets", () => {
    // REQ-1141: two TimeInputs (opens/closes) compose the "HH:MM-HH:MM" window string.
    const setEditingTable = renderForm(
      makeTable({ loadProtected: true, offPeakWindow: "00:00-03:00" }),
    );
    fireEvent.change(screen.getByTestId("off-peak-opens"), { target: { value: "01:00" } });
    expect(setEditingTable).toHaveBeenCalledWith(
      expect.objectContaining({ offPeakWindow: "01:00-03:00" }),
    );
    fireEvent.change(screen.getByTestId("off-peak-closes"), { target: { value: "05:00" } });
    expect(setEditingTable).toHaveBeenCalledWith(
      expect.objectContaining({ offPeakWindow: "00:00-05:00" }),
    );
  });

  it("edits Replicate through the shared drop-down and keeps a non-standard stored value", () => {
    const setEditingTable = renderForm(makeTable({ replicate: 750 }));
    const select = screen.getByTestId("table-replicate-select");
    expect(select).toHaveValue("Hot-750");
    fireEvent.click(select);
    const listbox = document.getElementById(select.getAttribute("aria-controls") as string);
    fireEvent.click(within(listbox as HTMLElement).getByText("Live if possible"));
    // An explicit choice is the table's own: it is not read only on schedule.
    expect(setEditingTable).toHaveBeenLastCalledWith(
      expect.objectContaining({ replicate: -1, loadProtected: false }),
    );
  });

  const SCHEDULED = "Always, source read only on schedule";
  const chooseReplicate = (text: string) => {
    const select = screen.getByTestId("table-replicate-select");
    fireEvent.click(select);
    const listbox = document.getElementById(select.getAttribute("aria-controls") as string);
    fireEvent.click(within(listbox as HTMLElement).getByText(text));
  };

  it("offers load protection as the last Replicate choice, with no drop-down of its own", () => {
    renderForm(makeTable());
    const select = screen.getByTestId("table-replicate-select");
    fireEvent.click(select);
    const listbox = document.getElementById(select.getAttribute("aria-controls") as string);
    const options = within(listbox as HTMLElement).getAllByRole("option");
    expect(options[0]).toHaveTextContent("Default");
    expect(options[options.length - 1]).toHaveTextContent(SCHEDULED);
    expect(screen.queryByText("Load Protected")).toBeNull();
  });

  it("saves load protection with the scheduled choice", () => {
    const setEditingTable = renderForm(makeTable());
    chooseReplicate(SCHEDULED);
    expect(setEditingTable).toHaveBeenLastCalledWith(
      expect.objectContaining({ replicate: 0, loadProtected: true }),
    );
  });

  it("opens a table with load protection of its own on the scheduled choice", () => {
    renderForm(makeTable({ loadProtected: true, replicate: 250 }));
    expect(screen.getByTestId("table-replicate-select")).toHaveValue(SCHEDULED);
    expect(screen.queryByTestId("off-peak-inherited")).toBeNull();
  });

  it("inherits both settings with Default", () => {
    const setEditingTable = renderForm(makeTable({ loadProtected: true, replicate: 0 }));
    chooseReplicate("Default");
    expect(setEditingTable).toHaveBeenLastCalledWith(
      expect.objectContaining({ replicate: null, loadProtected: null }),
    );
  });

  it("hides the off-peak window/zone when load protection resolves off", () => {
    // REQ-1141: the off-peak gates only apply to the load-protected scheduled snapshot; with load
    // protection off they have no effect and must not render.
    renderForm(makeTable({ loadProtected: false }));
    expect(screen.queryByTestId("off-peak-window")).toBeNull();
    expect(screen.queryByText(t("tableEditForm.offPeakTzLabel"))).toBeNull();
  });

  it("shows the off-peak fields when load protection inherits an on source", () => {
    // REQ-1141: inherit (loadProtected=null) resolves to the source's flag.
    renderForm(makeTable({ loadProtected: null }), vi.fn(), [
      { id: "src", loadProtected: true } as never,
    ]);
    expect(screen.getByTestId("off-peak-window")).toBeTruthy();
    expect(screen.getByTestId("off-peak-opens")).toBeTruthy();
    // The drop-down stays on Default, and the section says whose setting it is.
    expect(screen.getByTestId("table-replicate-select")).toHaveValue("Default");
    expect(screen.getByTestId("off-peak-inherited")).toHaveTextContent(
      "Inherited: this table's source is read only on schedule.",
    );
  });

  // A stored pair no choice of the drop-down makes: not read only on schedule, under a source
  // that is.
  it("says a table is not read only on schedule although its source is", () => {
    renderForm(makeTable({ loadProtected: false, replicate: null }), vi.fn(), [
      { id: "src", loadProtected: true } as never,
    ]);
    expect(screen.getByTestId("table-replicate-select")).toHaveValue("Default");
    expect(screen.getByTestId("table-not-scheduled-like-source")).toHaveTextContent(
      "Not read only on schedule, although its source is: a query may read the source.",
    );
  });

  it("says nothing of it for Default", () => {
    renderForm(makeTable({ loadProtected: null, replicate: null }), vi.fn(), [
      { id: "src", loadProtected: true } as never,
    ]);
    expect(screen.queryByTestId("table-not-scheduled-like-source")).toBeNull();
  });

  it("says nothing of it under a source that is read live", () => {
    renderForm(makeTable({ loadProtected: false, replicate: null }), vi.fn(), [
      { id: "src", loadProtected: false } as never,
    ]);
    expect(screen.queryByTestId("table-not-scheduled-like-source")).toBeNull();
  });

  it("marks Load and timeliness when a ttl signal has no Cache TTL", () => {
    renderForm(makeTable({ changeSignal: "ttl", cacheTtl: null, replicate: 0 }), vi.fn(), [
      { id: "src", cacheTtl: null } as never,
    ]);
    expect(screen.getByTestId("table-section-load-errors")).toHaveTextContent("1");
    expect(screen.queryByTestId("table-section-identity-errors")).toBeNull();
  });
});
