// Copyright (c) 2026 Kenneth Stott
// Canary: 858c808c-25f3-4756-bac6-9d1fa39c4d2a
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2109 (settled): every setting of a table or view is offered where it is created. The
// create form is the editor's own sections on the table as it will be registered: the same seven
// tabs, each with the editor's fields; what needs a saved table (running a check) waits until it
// exists, a description is written from the source table it will register, and its write grants
// are kept to be saved with it.

import { describe, it, expect, vi } from "vitest";
import { render, screen, fireEvent, waitFor } from "../../../test-utils/render";

// The table's class term reads the meta domain as the user: its own tests (termGrounding) hold it.
const toast = vi.hoisted(() => ({ notifySuccess: vi.fn() }));
vi.mock("../../../lib/notifySuccess", () => toast);
vi.mock("../TableClassTerm", () => ({ TableClassTerm: () => <span>class term</span> }));
vi.mock("../../../api/admin", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../api/admin")>()),
}));

import { TableEditForm } from "../TableEditForm";
import { draftFromRegistration, UNREGISTERED_ID } from "../draftTable";
import { registrationInput } from "../useCreateTable";
import { TABLE_SECTIONS, type TableSection } from "../tableSections";
import type { RegisteredTable } from "../../../types/admin";

const REGISTRATION = {
  input: {
    sourceId: "sales-pg",
    domainId: "sales",
    schemaName: "public",
    tableName: "trades",
    alias: "trades",
    description: "Trades as booked",
    discover: false,
    columns: [
      { name: "trade_id", dataType: "integer", visibleTo: ["analyst"], scope: "domain" },
      { name: "trade_date", dataType: "date", visibleTo: ["analyst"], scope: "domain" },
      { name: "updated_at", dataType: "timestamp", visibleTo: ["analyst"], scope: "domain" },
    ],
  },
  pagination: null,
  pagingKind: null,
  pagingCeilingRows: null,
  rowRules: [],
};

function renderForm(
  table: RegisteredTable,
  saved: RegisteredTable | null,
  section: TableSection,
  setEditingTable = vi.fn(),
) {
  render(
    <TableEditForm
      relationships={[]}
      section={section}
      onSectionChange={vi.fn()}
      savedProfilerId={null}
      domainChoices={[]}
      editingTable={table}
      savedTable={saved}
      setEditingTable={setEditingTable}
      editingColumnTypes={{}}
      cacheTtlEdits={{}}
      setCacheTtlEdits={vi.fn()}
      sources={[]}
      roles={[{ id: "analyst" } as never]}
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

const draft = draftFromRegistration(REGISTRATION);

describe("TableEditForm creating a table (REQ-2109)", () => {
  it("is the table as it will be registered, not yet given an id", () => {
    expect(draft).toMatchObject({
      id: UNREGISTERED_ID,
      tableName: "trades",
      materialize: false,
      businessKey: [],
    });
    expect(draft.columns.map((c) => c.columnName)).toEqual([
      "trade_id",
      "trade_date",
      "updated_at",
    ]);
  });

  for (const section of TABLE_SECTIONS) {
    it(`shows the ${section} section the editor shows`, () => {
      renderForm(draft, null, section);
      for (const tab of TABLE_SECTIONS)
        expect(screen.getByTestId(`table-section-${tab}`)).toBeInTheDocument();
      expect(screen.getByTestId(`table-section-${section}`)).toHaveAttribute(
        "aria-selected",
        "true",
      );
      expect(screen.getByTestId("table-edit-save")).toBeInTheDocument();
    });
  }

  it("offers the same fields on each section as the editor of the saved table", () => {
    const saved = { ...draft, id: 4 };
    for (const section of ["identity", "load", "query", "quality"] as TableSection[]) {
      renderForm(saved, saved, section);
      const editing = [...document.querySelectorAll("label")].map((l) => l.textContent);
      document.body.innerHTML = "";
      renderForm(draft, null, section);
      const creating = [...document.querySelectorAll("label")].map((l) => l.textContent);
      document.body.innerHTML = "";
      expect(creating, section).toEqual(editing);
    }
  });

  it("offers to write a description from the source table it will register", () => {
    renderForm(draft, null, "identity");
    expect(screen.getByTestId("description-field-generate")).toBeInTheDocument();
  });

  it("keeps its write grants to save with the table", async () => {
    const setEditingTable = renderForm(draft, null, "columns");
    fireEvent.click(screen.getByTestId("column-tab-writeGrants"));
    fireEvent.click(screen.getByTestId("write-grant-add"));
    fireEvent.click(screen.getByTestId("write-grants-save"));
    await waitFor(() =>
      expect(setEditingTable).toHaveBeenCalledWith(
        expect.objectContaining({
          writeGrants: [expect.objectContaining({ operation: "insert" })],
        }),
      ),
    );
    // REQ-2386: the keep is confirmed by a toast, not an inline banner.
    await waitFor(() =>
      expect(toast.notifySuccess).toHaveBeenCalledWith("Kept: saved with the table."),
    );
  });

  // REQ-1923 (amended 2026-12-12): the tag a source supplies shows before saving, and removed there
  // is not registered; put back, it is.
  it("shows the natural language columns its source supplies, each removable until saved", () => {
    const registration = {
      ...REGISTRATION,
      input: {
        ...REGISTRATION.input,
        columns: [
          ...REGISTRATION.input.columns,
          {
            name: "remarks",
            dataType: "text",
            visibleTo: ["analyst"],
            scope: "domain",
            suppliedTags: ["natural_language"],
          },
        ],
      },
    };
    const supplied = draftFromRegistration(registration);
    const setEditingTable = renderForm(supplied, null, "columns");
    expect(screen.getByTestId("register-prose-columns")).toHaveTextContent("remarks");
    const sent = (table: RegisteredTable) =>
      (registrationInput(table, registration, null).columns as Record<string, unknown>[]).at(-1);
    expect(sent(supplied)).toMatchObject({ suppliedTags: ["natural_language"] });

    const input = screen.getByRole("combobox", { name: "Natural language columns" });
    fireEvent.keyDown(input, { key: "Backspace", code: "Backspace" });
    const removed = setEditingTable.mock.calls[0][0] as RegisteredTable;
    expect(sent(removed)).toMatchObject({ suppliedTags: [] });
    expect(sent(removed)).not.toHaveProperty("declinedTags");
  });

  // REQ-826 (A MEASURED SIZE CAN BE DECLARED): registered or saved as it is, a measured size stays
  // measured; the column's checkbox declares it; another size declares itself.
  it("declares a measured size only when its checkbox is ticked", () => {
    const registration = {
      ...REGISTRATION,
      input: {
        ...REGISTRATION.input,
        columns: [
          {
            name: "ratio",
            dataType: "numeric(38,2)",
            measuredType: "numeric(38,2)",
            visibleTo: ["analyst"],
            scope: "domain",
          },
        ],
      },
    };
    const measured = draftFromRegistration(registration);
    const column = (over: object) => ({
      ...measured,
      columns: [{ ...measured.columns[0], ...over }],
    });
    const sent = (table: RegisteredTable) =>
      (registrationInput(table, registration, null).columns as Record<string, unknown>[])[0];
    expect(sent(measured).declareSize).toBeUndefined();
    expect(sent(measured)).not.toHaveProperty("measuredType");
    expect(sent(column({ declareSize: true })).declareSize).toBe(true);
    expect(sent(column({ declareSize: true, dataType: "text" })).declareSize).toBeUndefined();

    renderForm(measured, null, "columns");
    fireEvent.click(screen.getByTestId("column-tab-type"));
    expect(screen.getByRole("checkbox", { name: "Declare this size" })).not.toBeChecked();
  });

  it("shows no natural language field where the source supplies none", () => {
    renderForm(draft, null, "columns");
    expect(screen.queryByTestId("register-prose-columns")).toBeNull();
  });

  it("registers every setting of the form in one input, its own-mutation settings with it", () => {
    const set: RegisteredTable = {
      ...draft,
      enableAggregates: true,
      alias: "trade_log",
      gqlNamingConvention: "snake",
      roleTtl: [{ role: "analyst", ttl: 60 }],
      replicate: -1,
      writeGrants: [
        {
          role: "analyst",
          operation: "update",
          columns: ["trade_date"],
          rows: null,
          check: null,
          presets: [],
        },
      ],
    };
    const input = registrationInput(set, REGISTRATION, 600);
    expect(input).toMatchObject({
      sourceId: "sales-pg",
      tableName: "trades",
      alias: "trade_log",
      enableAggregates: true,
      cacheTtl: 600,
      discover: false,
      gqlNamingConvention: "snake",
      roleTtl: [{ role: "analyst", ttl: 60 }],
      replicate: -1,
      writeGrants: [{ role: "analyst", operation: "update", columns: ["trade_date"] }],
    });
    // REQ-1921: a registration is live; the input carries no draft setting.
    expect(input).not.toHaveProperty("draft");
    expect((input.columns as { name: string }[]).map((c) => c.name)).toEqual([
      "trade_id",
      "trade_date",
      "updated_at",
    ]);
  });

  // REQ-2400: aggregates are on by default for a registered table; the Query section turns
  // them off, and the registration then carries them off.
  it("registers a table with aggregates on unless the form turns them off", () => {
    expect(draft.enableAggregates).toBe(true);
    expect(registrationInput(draft, REGISTRATION, null)).toMatchObject({
      enableAggregates: true,
    });
    const setEditingTable = renderForm(draft, null, "query");
    const box = screen.getByLabelText("Enable Aggregates");
    expect(box).toBeChecked();
    fireEvent.click(box);
    expect(setEditingTable).toHaveBeenCalledWith(
      expect.objectContaining({ enableAggregates: false }),
    );
    const off = { ...draft, enableAggregates: false };
    expect(registrationInput(off, REGISTRATION, null)).toMatchObject({
      enableAggregates: false,
    });
  });

  it("sends no write grants when the form set none: they are governance of their own", () => {
    expect(registrationInput(draft, REGISTRATION, null)).not.toHaveProperty("writeGrants");
  });

  it("registers a view under the name its form holds, not the one the create step named", () => {
    const view = { ...draft, tableName: "trades_copy", viewSql: "SELECT 1 AS x" };
    expect(registrationInput(view, REGISTRATION, null)).toMatchObject({ tableName: "trades_copy" });
  });
});
