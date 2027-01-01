// Copyright (c) 2026 Kenneth Stott
// Canary: 048aa88b-e89c-4305-88df-dbf646f313d2
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2367 (amended 2026-12-24, A LIST INSIDE A PANEL OR DIALOG PAGES TOO): a table's columns, in
// its editors, its panel and its Testing tab, and who reads one, each draw one page of 50 rows out
// of 1,000. An edit names a column by its place among all, is kept while another page is shown, and
// a Save refused over a column opens the page it is on, as a link naming one does.

import { useState } from "react";
import { describe, expect, it, vi } from "vitest";
vi.mock("../../../context/AuthContext", () => ({
  useAuth: () => ({ capabilities: ["table_registration"] }),
}));
vi.mock("../TableClassTerm", () => ({ TableClassTerm: () => null }));
vi.mock("../../../components/TagControl", () => ({ TagControl: () => null }));
vi.mock("../../../api/fakes", () => ({
  fetchFakeCatalog: () => new Promise(() => undefined),
  proposeFakes: vi.fn(),
}));
const access = vi.hoisted(() => ({ fetchTableAccess: vi.fn() }));
vi.mock("../../../api/roleRights", () => access);
import { editorOf, typeInto } from "../../../test-utils/codeEditor";
import { act, fireEvent, render, screen, within } from "../../../test-utils/render";
import { ColumnsTable } from "../ColumnsTable";
import { TableAccessPanel } from "../TableAccessPanel";
import { TableColumnsSection } from "../TableColumnsSection";
import { TableReadView } from "../TableReadView";
import type { ColumnForm } from "../types";
import type { ComputedColumn, RegisteredTable, TableColumn } from "../../../types/admin";

const N = 1000;
const PAGE = 50;
const names = Array.from({ length: N }, (_, i) => `c${String(i).padStart(4, "0")}`);
const rowsOf = (prefix: string) => document.querySelectorAll(`[data-testid^="${prefix}"]`).length;
const toPage = (pager: string, n: number) =>
  fireEvent.click(within(screen.getByTestId(pager)).getByRole("button", { name: String(n) }));

const formColumn = (name: string): ColumnForm => ({
  name,
  selected: true,
  dataType: "integer",
  isPrimaryKey: false,
  visibleTo: [],
  masks: [],
  alias: "",
  description: "",
  scope: "domain",
  nativeFilterType: null,
});

const tableColumn = (columnName: string, i: number) =>
  ({
    id: i,
    columnName,
    alias: null,
    computedSqlAlias: columnName,
    description: null,
    dataType: "numeric",
    subtype: null,
    visibleTo: [],
    masks: [],
    scope: "domain",
    nativeFilterType: null,
  }) as unknown as TableColumn;

describe("Register Table's columns", () => {
  const edits = vi.fn();
  function Editor({ count = N }: { count?: number }) {
    const [columns, setColumns] = useState(() => names.slice(0, count).map(formColumn));
    const [refused, setRefused] = useState<{ column: string } | null>(null);
    return (
      <>
        <button onClick={() => setRefused({ column: "c0760" })}>refuse</button>
        <ColumnsTable
          columns={columns}
          updateCol={(i, key, value) => {
            edits(i, key, value);
            setColumns((held) => held.map((c, n) => (n === i ? { ...c, [key]: value } : c)));
          }}
          roles={[]}
          irTypes={["integer", "text"]}
          sourceType="postgresql"
          refusedColumn={refused}
        />
      </>
    );
  }
  const drawn = () => rowsOf("register-table-col-selected-");

  it("draws 50 of 1,000, and no pager at 50", () => {
    const { unmount } = render(<Editor />);
    expect(drawn()).toBe(PAGE);
    unmount();
    render(<Editor count={PAGE} />);
    expect(drawn()).toBe(PAGE);
    expect(screen.queryByTestId("columns-list-pager")).toBeNull();
  });

  it("edits the column on the page shown, and keeps the edit while another page is", () => {
    edits.mockClear();
    render(<Editor />);
    toPage("columns-list-pager", 2);
    fireEvent.click(screen.getByTestId("register-table-col-selected-c0053"));
    expect(edits).toHaveBeenCalledWith(53, "selected", false);
    toPage("columns-list-pager", 1);
    expect(screen.queryByTestId("register-table-col-selected-c0053")).toBeNull();
    expect(screen.getByTestId("register-table-col-selected-c0003")).toBeChecked();
    toPage("columns-list-pager", 2);
    expect(screen.getByTestId("register-table-col-selected-c0053")).not.toBeChecked();
  });

  it("opens the page of the column Save was refused over, at each refusal", () => {
    render(<Editor />);
    fireEvent.click(screen.getByText("refuse"));
    expect(screen.getByTestId("register-table-col-selected-c0760")).toBeInTheDocument();
    toPage("columns-list-pager", 1);
    expect(screen.queryByTestId("register-table-col-selected-c0760")).toBeNull();
    fireEvent.click(screen.getByText("refuse"));
    expect(screen.getByTestId("register-table-col-selected-c0760")).toBeInTheDocument();
  });
});

describe("read-only columns", () => {
  it("draw 50 of 1,000, opening on the page of the column a link names", () => {
    const view = (marked?: string) => (
      <ColumnsTable
        readOnly
        columns={names.map(formColumn)}
        roles={[]}
        irTypes={[]}
        sourceType=""
        testId="contract"
        marked={marked}
      />
    );
    const { unmount } = render(view());
    expect(rowsOf("contract-col-")).toBe(PAGE);
    unmount();
    render(view("c0760"));
    expect(rowsOf("contract-col-")).toBe(PAGE);
    expect(screen.getByTestId("contract-col-c0760")).toHaveAttribute("data-linked", "true");
  });
});

describe("a saved table's column editor", () => {
  const edits = vi.fn();
  function Editor({ computed = [] }: { computed?: ComputedColumn[] }) {
    const [columns, setColumns] = useState(() => names.map(tableColumn));
    const [computedColumns, setComputed] = useState(computed);
    const [refused, setRefused] = useState<{ column: string } | null>(null);
    return (
      <>
        <button onClick={() => setRefused({ column: "c0760" })}>refuse</button>
        <TableColumnsSection
          editingTable={
            { id: 1, sourceId: "pg", columns, computedColumns } as unknown as RegisteredTable
          }
          updateEditCol={
            ((i: number, key: string, value: unknown) => {
              edits(i, key, value);
              setColumns((held) => held.map((c, n) => (n === i ? { ...c, [key]: value } : c)));
            }) as never
          }
          editSource={undefined}
          writeGrants={null}
          roles={[]}
          hidingOnly={false}
          onComputedChange={setComputed}
          refusedColumn={refused}
        />
      </>
    );
  }

  it("draws 50 of 1,000 on every tab, and an edit is kept across pages", () => {
    edits.mockClear();
    render(<Editor />);
    expect(rowsOf("column-row-")).toBe(PAGE);
    toPage("table-columns-pager", 2);
    const alias = () =>
      within(screen.getByTestId("column-row-c0053")).getByRole("textbox", { name: "SQL Alias" });
    fireEvent.change(alias(), { target: { value: "renamed" } });
    expect(edits).toHaveBeenCalledWith(53, "alias", "renamed");
    toPage("table-columns-pager", 1);
    toPage("table-columns-pager", 2);
    expect(alias()).toHaveValue("renamed");
    fireEvent.click(screen.getByTestId("column-tab-access"));
    expect(rowsOf("column-row-")).toBe(PAGE);
    fireEvent.click(screen.getByTestId("column-tab-testing"));
    expect(rowsOf("testdata-row-")).toBe(PAGE);
    toPage("testdata-columns-pager", 3);
    fireEvent.change(screen.getByTestId("testdata-rule-c0101"), { target: { value: "unique" } });
    expect(edits).toHaveBeenCalledWith(101, "syntheticRule", "unique");
  });

  it("keeps a size typed in part while another page is shown", () => {
    render(<Editor />);
    fireEvent.click(screen.getByTestId("column-tab-type"));
    const precision = () =>
      within(screen.getByTestId("edit-table-col-numeric-size-c0001")).getAllByRole("textbox")[0];
    fireEvent.change(precision(), { target: { value: "12" } });
    toPage("table-columns-pager", 2);
    toPage("table-columns-pager", 1);
    expect(precision()).toHaveValue("12");
  });

  it("opens the page of the column Save was refused over", () => {
    render(<Editor />);
    expect(screen.queryByTestId("column-row-c0760")).toBeNull();
    fireEvent.click(screen.getByText("refuse"));
    expect(screen.getByTestId("column-row-c0760")).toBeInTheDocument();
  });

  it("lists computed columns after the table's own, edits the one shown and opens one added", async () => {
    render(
      <Editor
        computed={names
          .slice(0, 60)
          .map((n) => ({ name: `x${n}`, expression: "1", dataType: null, piiTerm: null }))}
      />,
    );
    expect(rowsOf("computed-column-x")).toBe(0);
    toPage("table-columns-pager", 22);
    expect(rowsOf("computed-column-x")).toBe(10);
    fireEvent.click(screen.getByTestId("computed-column-remove-xc0055"));
    expect(screen.queryByTestId("computed-column-xc0055")).toBeNull();
    expect(screen.getByTestId("computed-column-xc0054")).toBeInTheDocument();
    toPage("table-columns-pager", 1);
    fireEvent.click(screen.getByTestId("computed-column-add"));
    fireEvent.change(await screen.findByTestId("computed-column-name"), {
      target: { value: "added" },
    });
    act(() => typeInto(editorOf("computed-column-expression"), "1"));
    fireEvent.click(screen.getByTestId("computed-column-apply"));
    expect(screen.getByTestId("computed-column-added")).toBeInTheDocument();
  });
});

describe("a table's panel", () => {
  const table = {
    id: 7,
    sourceId: "pg",
    domainId: "sales",
    tableName: "orders",
    columns: names.map(tableColumn),
    computedColumns: [],
    writeGrants: [],
    derivedTags: [],
    productIds: [],
    qualityCheckers: [],
    uniqueConstraints: [],
    writeOps: [],
    businessKey: [],
    mvPrimaryKey: [],
    roleTtl: [],
    implicitMeasures: [],
    implicitDimensions: [],
  } as unknown as RegisteredTable;
  const view = (column?: string) => (
    <TableReadView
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
      startEditing={vi.fn()}
      handleDelete={vi.fn()}
      onWithdraw={vi.fn()}
      onPutBack={vi.fn()}
      putBackRegions={null}
      handleProfile={vi.fn()}
      onPreview={vi.fn()}
      relationships={[]}
      actingRole={null}
      roles={[]}
      section="columns"
      onSectionChange={vi.fn()}
      column={column}
    />
  );

  it("draws 50 of 1,000 columns, opening on the page of the column a link names", () => {
    const { unmount } = render(view());
    expect(rowsOf("table-read-column-")).toBe(PAGE);
    expect(screen.getByTestId("table-read-columns-pager")).toBeInTheDocument();
    unmount();
    render(view("c0760"));
    expect(rowsOf("table-read-column-")).toBe(PAGE);
    expect(screen.getByTestId("table-read-column-c0760")).toHaveAttribute("data-linked", "true");
  });

  it("draws 50 of the 1,000 roles that read a column", async () => {
    access.fetchTableAccess.mockResolvedValue({
      table_id: 7,
      withdrawn: false,
      columns: [
        {
          name: "amount",
          scope: "domain",
          access: names.map((role) => ({
            role,
            standard: false,
            read: true,
            write: [],
            mask: null,
            row_rule: null,
            granted_by: null,
            via: [],
            reach: "domain",
          })),
        },
      ],
    });
    render(<TableAccessPanel tableId={7} />);
    await screen.findByTestId("table-access-role-c0000");
    expect(rowsOf("table-access-role-")).toBe(PAGE);
    act(() => toPage("table-access-7-pager", 2));
    expect(screen.getByTestId("table-access-role-c0050")).toBeInTheDocument();
  });
});
