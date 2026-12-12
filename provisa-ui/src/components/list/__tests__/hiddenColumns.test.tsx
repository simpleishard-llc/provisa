// Copyright (c) 2026 Kenneth Stott
// Canary: 9d014638-034a-4ae9-a905-e186448f44e6
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// A list in a room made too narrow for it (a panel opened beside it) gives up the columns that may
// give way, also where the list, already at its least width, changes no further itself.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { Table } from "@mantine/core";
import { act, render, screen } from "../../../test-utils/render";
import { ListRow } from "../ListTable";
import { SortGroupTable } from "../SortGroupTable";

let report: () => void;
let room: number;

/** The list's least width: 400, and 100 more for the column that may give way while it shows. */
const listWidth = () =>
  screen.getByText("Extra").closest("th")!.className.includes("hidden") ? 400 : 500;

beforeEach(() => {
  room = 1000;
  vi.stubGlobal(
    "ResizeObserver",
    class {
      constructor(callback: () => void) {
        report = callback;
      }
      observe() {}
      unobserve() {}
      disconnect() {}
    },
  );
  vi.spyOn(HTMLElement.prototype, "clientWidth", "get").mockImplementation(() => room);
  vi.spyOn(HTMLElement.prototype, "offsetWidth", "get").mockImplementation(() =>
    Math.max(listWidth(), room),
  );
});
afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe("a list's columns that give way", () => {
  it("go when the room narrows past the list's least width, and come back with it", () => {
    render(
      <SortGroupTable
        testPrefix="t"
        rows={[{ id: "a" }]}
        columns={[
          { key: "name", label: "Name", sortValue: (r) => r.id },
          { key: "extra", label: "Extra", sortValue: (r) => r.id },
        ]}
        headers={[{ col: "name" }, { col: "extra", hide: 1 }]}
        colSpan={2}
        rowKey={(r) => r.id}
        render={(r) => (
          <ListRow key={r.id}>
            <Table.Td>{r.id}</Table.Td>
            <Table.Td>more</Table.Td>
          </ListRow>
        )}
      />,
    );
    act(() => report());
    expect(listWidth()).toBe(500);
    // The room and the list report once, together.
    room = 450;
    act(() => report());
    expect(listWidth()).toBe(400);
    room = 1000;
    act(() => report());
    expect(listWidth()).toBe(500);
  });
});
