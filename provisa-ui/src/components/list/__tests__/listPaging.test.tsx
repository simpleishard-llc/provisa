// Copyright (c) 2026 Kenneth Stott
// Canary: 5d7a3e92-0b4c-4f81-9a26-c1e8d3b7f604
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2367: every list pages its rows through the one shared list paging, so no list draws more
// than one page of rows however many items it holds; filter, sort and group run over every row.

import { useState } from "react";
import { describe, it, expect } from "vitest";
import { act, renderHook } from "@testing-library/react";
import { fireEvent, render, screen } from "../../../test-utils/render";
import { Table } from "@mantine/core";
import { LIST_PAGE_SIZE, useListSortGroup, type ListColumn } from "../useListSortGroup";
import { SortGroupTable } from "../SortGroupTable";
import { ListEmpty, ListHead, ListItems, ListPager, ListRow, ListTable } from "../ListTable";

interface Item {
  id: string;
  name: string;
  team: string;
}

const COUNT = 10_000;
const ITEMS: Item[] = Array.from({ length: COUNT }, (_, i) => ({
  id: `i${String(i).padStart(5, "0")}`,
  name: `item-${String(COUNT - i).padStart(5, "0")}`,
  team: `team-${i % 4}`,
}));

const COLUMNS: ListColumn<Item>[] = [
  { key: "id", label: "Id", sortValue: (r) => r.id },
  { key: "name", label: "Name", sortValue: (r) => r.name },
  { key: "team", label: "Team", sortValue: (r) => r.team, groupValue: (r) => r.team },
];

const bodyRows = () => document.querySelectorAll("tbody tr.list-row");

function Harness({ rows }: { rows: Item[] }) {
  const [search, setSearch] = useState("");
  const shown = rows.filter((r) => r.name.includes(search));
  return (
    <>
      <input aria-label="filter" value={search} onChange={(e) => setSearch(e.target.value)} />
      <SortGroupTable
        rows={shown}
        columns={COLUMNS}
        headers={[{ col: "id" }, { col: "name" }, { col: "team" }]}
        colSpan={3}
        rowKey={(r) => r.id}
        testPrefix="scale"
        empty="none"
        render={(r) => (
          <ListRow testId={`row-${r.id}`}>
            <Table.Td>{r.id}</Table.Td>
            <Table.Td>{r.name}</Table.Td>
            <Table.Td>{r.team}</Table.Td>
          </ListRow>
        )}
      />
    </>
  );
}

describe("REQ-2367 list paging with 10,000 items", () => {
  it("draws at most one page of rows", () => {
    render(<Harness rows={ITEMS} />);
    expect(bodyRows().length).toBe(LIST_PAGE_SIZE);
    expect(screen.getByTestId("scale-pager")).toBeInTheDocument();
  });

  it("a filter finds an item that is on a later page", () => {
    render(<Harness rows={ITEMS} />);
    // item-00001 is the last of the 10,000 in list order, 199 pages in.
    expect(screen.queryByTestId("row-i09999")).toBeNull();
    fireEvent.change(screen.getByLabelText("filter"), { target: { value: "item-00001" } });
    expect(screen.getByTestId("row-i09999")).toBeInTheDocument();
    expect(bodyRows().length).toBe(1);
  });

  it("sort orders across every page, not the page shown", () => {
    render(<Harness rows={ITEMS} />);
    // Unsorted, the first row is i00000 (name item-10000). Sorted by name, the first is the item
    // that is last in list order.
    fireEvent.click(screen.getByTestId("scale-sort-name"));
    expect(bodyRows()[0]).toHaveAttribute("data-testid", "row-i09999");
    expect(bodyRows().length).toBe(LIST_PAGE_SIZE);
  });

  it("the pager moves to the next page of the whole list", () => {
    render(<Harness rows={ITEMS} />);
    fireEvent.click(screen.getByRole("button", { name: "2" }));
    expect(bodyRows()[0]).toHaveAttribute("data-testid", `row-${ITEMS[LIST_PAGE_SIZE].id}`);
    expect(bodyRows().length).toBe(LIST_PAGE_SIZE);
  });

  it("a grouped list pages within its groups: rows drawn stay at one page, led by the group", () => {
    render(<Harness rows={ITEMS} />);
    fireEvent.click(screen.getByTestId("scale-group-team"));
    expect(bodyRows().length).toBeLessThanOrEqual(LIST_PAGE_SIZE);
    // The first page opens inside the first group, its heading first.
    expect(document.querySelector("tbody tr")?.textContent).toMatch(/Team: team-0/);
    fireEvent.click(screen.getByRole("button", { name: "3" }));
    // A page that starts inside a group is led by that group's heading.
    const first = document.querySelector("tbody tr");
    expect(first?.textContent).toMatch(/Team: team-0/);
    expect(bodyRows().length).toBeLessThanOrEqual(LIST_PAGE_SIZE);
  });

  it("a collapsed group contributes only its heading to the pages", () => {
    const { result } = renderHook(() => useListSortGroup(ITEMS, COLUMNS, "p", null, ["team"]));
    expect(result.current.pageCount).toBeGreaterThan(1);
    act(() => {
      for (const t of ["team-0", "team-1", "team-2", "team-3"]) result.current.toggleCollapsed(t);
    });
    expect(result.current.items.length).toBe(4);
    expect(result.current.pageCount).toBe(1);
  });
});

describe("REQ-2367 list parts", () => {
  it("ListItems draws the state's page by default, and the pager is absent for one page", () => {
    const short = ITEMS.slice(0, 5);
    function Short() {
      const state = useListSortGroup(short, COLUMNS, "short");
      return (
        <>
          <ListTable>
            <ListHead
              sortGroup={state}
              columns={[{ col: "id" }, { col: "name" }, { col: "team" }]}
            />
            <Table.Tbody>
              {short.length === 0 && <ListEmpty colSpan={3}>none</ListEmpty>}
              <ListItems
                state={state}
                colSpan={3}
                rowKey={(r) => r.id}
                render={(r) => (
                  <ListRow>
                    <Table.Td>{r.id}</Table.Td>
                    <Table.Td>{r.name}</Table.Td>
                    <Table.Td>{r.team}</Table.Td>
                  </ListRow>
                )}
              />
            </Table.Tbody>
          </ListTable>
          <ListPager state={state} />
        </>
      );
    }
    render(<Short />);
    expect(bodyRows().length).toBe(5);
    expect(screen.queryByTestId("short-pager")).toBeNull();
  });

  it("the page index is clamped when a filter leaves fewer pages", () => {
    const { result, rerender } = renderHook(
      ({ rows }: { rows: Item[] }) => useListSortGroup(rows, COLUMNS, "p"),
      { initialProps: { rows: ITEMS } },
    );
    act(() => result.current.setPage(150));
    expect(result.current.page).toBe(150);
    rerender({ rows: ITEMS.slice(0, 120) });
    expect(result.current.page).toBe(2);
    expect(result.current.paged.length).toBe(20);
  });
});
