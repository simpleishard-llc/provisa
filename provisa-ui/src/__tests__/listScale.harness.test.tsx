// Copyright (c) 2026 Kenneth Stott
// Canary: 612e34f4-c476-438c-8da4-9ae9c79a922d
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2367: the list scale harness. Mounts a list of 10,000 items and records the time to first
// render, to sort and to filter. With LIST_SCALE_REPORT=<label> it writes the table to
// .render-harness/list-scale-<label>.md. The same file runs on a checkout before the paging, which
// is how the before column is measured.

import { useState } from "react";
import { describe, it, expect } from "vitest";
import { writeFileSync } from "node:fs";
import { resolve } from "node:path";
import { fireEvent, render, screen } from "../test-utils/render";
import { Table } from "@mantine/core";
import { useListSortGroup, type ListColumn } from "../components/list/useListSortGroup";
import { ListHead, ListItems, ListRow, ListTable } from "../components/list/ListTable";

const COUNT = 10_000;
interface Item {
  id: string;
  name: string;
  team: string;
  note: string;
}
const ITEMS: Item[] = Array.from({ length: COUNT }, (_, i) => ({
  id: `i${String(i).padStart(5, "0")}`,
  name: `item-${String(COUNT - i).padStart(5, "0")}`,
  team: `team-${i % 4}`,
  note: `a note about item number ${i}`,
}));
const COLUMNS: ListColumn<Item>[] = [
  { key: "id", label: "Id", sortValue: (r) => r.id },
  { key: "name", label: "Name", sortValue: (r) => r.name },
  { key: "team", label: "Team", sortValue: (r) => r.team, groupValue: (r) => r.team },
  { key: "note", label: "Note", sortValue: (r) => r.note },
];

function SharedList() {
  const [search, setSearch] = useState("");
  const shown = ITEMS.filter((r) => r.name.includes(search));
  const state = useListSortGroup(shown, COLUMNS, "scale");
  return (
    <>
      <input aria-label="filter" value={search} onChange={(e) => setSearch(e.target.value)} />
      <ListTable>
        <ListHead
          sortGroup={state}
          columns={[{ col: "id" }, { col: "name" }, { col: "team" }, { col: "note" }]}
        />
        <Table.Tbody>
          <ListItems
            state={state}
            colSpan={4}
            rowKey={(r) => r.id}
            render={(r) => (
              <ListRow>
                <Table.Td>{r.id}</Table.Td>
                <Table.Td>{r.name}</Table.Td>
                <Table.Td>{r.team}</Table.Td>
                <Table.Td>{r.note}</Table.Td>
              </ListRow>
            )}
          />
        </Table.Tbody>
      </ListTable>
    </>
  );
}

const timed = (fn: () => void): number => {
  const t0 = performance.now();
  fn();
  return Math.round(performance.now() - t0);
};

describe("REQ-2367 list scale harness", () => {
  it("the shared list layer with 10,000 items", () => {
    const first = timed(() => {
      render(<SharedList />);
    });
    const drawn = document.querySelectorAll("tbody tr.list-row").length;
    const sort = timed(() => fireEvent.click(screen.getByTestId("scale-sort-name")));
    const filter = timed(() =>
      fireEvent.change(screen.getByLabelText("filter"), { target: { value: "item-00001" } }),
    );
    const found = document.querySelectorAll("tbody tr.list-row").length;
    expect(found).toBe(1);
    const label = process.env.LIST_SCALE_REPORT;
    if (label) {
      writeFileSync(
        resolve(process.cwd(), "..", ".render-harness", `list-scale-${label}.md`),
        `| list | rows drawn | first render ms | sort ms | filter ms |\n|---|---|---|---|---|\n` +
          `| shared list layer, 10,000 items | ${drawn} | ${first} | ${sort} | ${filter} |\n`,
      );
    }
  });
});
