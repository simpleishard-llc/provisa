// Copyright (c) 2026 Kenneth Stott
// Canary: 86fd88c4-3004-4426-82dd-7f13ca477999
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277: a detail panel's columns by table: searched, one height, only the rows in view drawn.

import { describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, within } from "../../../test-utils/render";
import { ColumnsByTable, type ListedColumn } from "../ColumnsByTable";
import { COLUMNS_MAX_HEIGHT, COLUMNS_ROW_HEIGHT } from "../columnsByTableSize";

vi.mock("../../../context/AuthContext", () => ({
  useAuth: () => ({
    capabilities: ["access_config", "table_registration", "source_registration"],
  }),
}));

const COLUMNS: ListedColumn[] = [
  { tableId: 7, table: "sales.orders", column: "margin", role: "analyst" },
  { tableId: 7, table: "sales.orders", column: "discount", role: "steward" },
  { tableId: 9, table: "hr.staff", column: "salary", role: "steward" },
];
const search = (value: string) =>
  fireEvent.change(screen.getByTestId("cols-search"), { target: { value } });
const lines = () => within(screen.getByTestId("cols")).queryAllByRole("listitem");
const texts = () => lines().map((li) => li.textContent);
const open = (id: number) => fireEvent.click(screen.getByTestId(`cols-toggle-${id}`));

describe("the columns of a detail panel, by table", () => {
  it("lists one row per table: its name a link, its number of columns and their roles", () => {
    render(<ColumnsByTable columns={COLUMNS} testId="cols" />);
    expect(texts()).toEqual([
      "sales.orders2 columnsrestricted to analyst, steward",
      "hr.staff1 columnrestricted to steward",
    ]);
    const links = within(lines()[0]).getAllByRole("link");
    expect(links.map((a) => a.textContent)).toEqual(["sales.orders", "analyst", "steward"]);
    expect(links[0]).toHaveAttribute("href", "/tables?table=7");
  });

  it("opens a row to its columns, each a link, and closes it", () => {
    render(<ColumnsByTable columns={COLUMNS} testId="cols" />);
    expect(screen.getByTestId("cols-toggle-7")).toHaveAttribute("aria-expanded", "false");
    open(7);
    expect(screen.getByTestId("cols-toggle-7")).toHaveAttribute("aria-expanded", "true");
    expect(texts().slice(1, 3)).toEqual([
      "margin, restricted to analyst",
      "discount, restricted to steward",
    ]);
    const links = within(screen.getByTestId("cols-column-7-margin")).getAllByRole("link");
    expect(links.map((a) => a.getAttribute("href"))).toEqual([
      expect.stringMatching(/^\/tables.*7.*margin/),
      expect.stringMatching(/^\/security\/roles.*analyst/),
    ]);
    open(7);
    expect(lines()).toHaveLength(2);
  });

  it("finds a table by its name, closed, with all its columns", () => {
    render(<ColumnsByTable columns={COLUMNS} testId="cols" />);
    search("orders");
    expect(texts()).toEqual(["sales.orders2 columnsrestricted to analyst, steward"]);
  });

  it("finds a column by its name and opens its table to it", () => {
    render(<ColumnsByTable columns={COLUMNS} testId="cols" />);
    search("marg");
    expect(texts()).toEqual([
      "sales.orders1 of 2 columnsrestricted to analyst, steward",
      "margin, restricted to analyst",
    ]);
    // The table and the column together, as the row's words or as one name.
    search("orders discount");
    expect(texts()[1]).toBe("discount, restricted to steward");
    search("sales.orders.discount");
    expect(texts()[1]).toBe("discount, restricted to steward");
    // What a search opened can be closed; the next search opens its own.
    open(7);
    expect(lines()).toHaveLength(1);
    search("discount");
    expect(lines()).toHaveLength(2);
    // Cleared, the list is as it was.
    search("");
    expect(lines()).toHaveLength(2);
    expect(screen.queryByTestId("cols-column-7-discount")).toBeNull();
  });

  it("finds columns by role", () => {
    render(<ColumnsByTable columns={COLUMNS} testId="cols" />);
    search("analyst");
    expect(texts()).toEqual(["sales.orders1 of 2 columnsrestricted to analyst, steward"]);
  });

  it("says so when nothing matches, and clears the search", () => {
    render(<ColumnsByTable columns={COLUMNS} testId="cols" />);
    search("zebra");
    expect(screen.getByTestId("cols-none")).toHaveTextContent("No column matches.");
    expect(lines()).toHaveLength(0);
    fireEvent.click(screen.getByTestId("cols-none-action"));
    expect(screen.getByTestId("cols-search")).toHaveValue("");
    expect(lines()).toHaveLength(2);
  });

  it("takes only the height a short list needs", () => {
    render(<ColumnsByTable columns={COLUMNS} testId="cols" />);
    expect(screen.getByTestId("cols-scroller")).toHaveStyle({
      height: `${2 * COLUMNS_ROW_HEIGHT}px`,
    });
  });

  it("holds thousands of columns in one height and draws only the rows in view", () => {
    const many = Array.from({ length: 5000 }, (_, i) => ({
      tableId: 1,
      table: "big.wide",
      column: `c${i}`,
      role: "steward",
    }));
    render(<ColumnsByTable columns={many} testId="cols" />);
    open(1);
    const scroller = screen.getByTestId("cols-scroller");
    expect(scroller).toHaveStyle({ height: `${COLUMNS_MAX_HEIGHT}px` });
    expect(lines().length).toBeLessThan(40);
    fireEvent.scroll(scroller, { target: { scrollTop: 3000 * COLUMNS_ROW_HEIGHT } });
    expect(lines().length).toBeLessThan(40);
    expect(screen.getByTestId("cols-column-1-c3000")).toBeInTheDocument();
    expect(screen.queryByTestId("cols-column-1-c0")).toBeNull();
    // A search from far down the list starts at its top.
    search("c4999");
    expect(scroller.scrollTop).toBe(0);
    expect(texts()).toEqual([
      "big.wide1 of 5000 columnsrestricted to steward",
      "c4999, restricted to steward",
    ]);
  });

  it("names the source beside the table where the columns give one, and no role where none", () => {
    render(
      <ColumnsByTable
        columns={[{ tableId: 1, table: "public.customers", column: "email", source: "crm" }]}
        testId="cols"
      />,
    );
    expect(texts()).toEqual(["public.customers1 columncrm"]);
    expect(screen.getByRole("link", { name: "crm" })).toHaveAttribute(
      "href",
      "/sources?expanded=crm",
    );
    open(1);
    expect(texts()[1]).toBe("email");
  });
});
