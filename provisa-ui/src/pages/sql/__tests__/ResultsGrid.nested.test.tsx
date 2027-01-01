// Copyright (c) 2026 Kenneth Stott
// Canary: ca8d19cd-6a84-4cf0-8b12-8cb3e10fa09c
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.
// REQ-2427 (issue 469): the SQL results grid draws a nested record as columns and a list as a
// subtable, each with what the grid gives any column.

import { useEffect } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import userEvent from "@testing-library/user-event";
import { act, render, screen, waitFor, within } from "../../../test-utils/render";
import { columnKeys, columnLabel, rowByKeys } from "../../../lib/columnKeys";
import { dataSheet, downloadXlsx } from "../exportXlsx";
import { ResultsGrid } from "../ResultsGrid";
import { useResultsGrid, type ResultsGridState } from "../useResultsGrid";

vi.mock("../exportXlsx", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../exportXlsx")>()),
  downloadXlsx: vi.fn(),
}));
vi.mock("@mantine/notifications", () => ({ notifications: { show: vi.fn() } }));

const COLUMNS = ["id", "contact", "pets"];
const PET = (name: string, ...toys: string[]) => ({ name, toys });
const ROWS = [
  { id: 1, contact: { email: "ann@x.com", phone: "1" }, pets: [PET("Rex", "ball", "bone")] },
  { id: 2, contact: null, pets: [] },
  { id: 3, contact: { email: "cy@x.com", phone: "3" }, pets: [PET("Tom"), PET("Zoe", "mouse")] },
];

let state: ResultsGridState;
function Grid({
  rows = ROWS,
  columns = COLUMNS,
  types,
}: {
  rows?: Record<string, unknown>[];
  columns?: string[];
  types?: Record<string, string>;
}) {
  const grid = useResultsGrid(rows, columns, undefined, undefined, types, true);
  useEffect(() => {
    state = grid;
  });
  return <ResultsGrid grid={grid} totalRowCount={rows.length} />;
}

/** The value of `column` in each row the grid shows, subtables left out. */
function shown(column: string): string[] {
  const at = state.displayColumns.indexOf(column) + (state.lists.size > 0 ? 1 : 0);
  return [...document.querySelectorAll(".sql-results-table > tbody > tr:not(.nested-under)")].map(
    (tr) => tr.children[at]?.textContent ?? "",
  );
}

let blobs: Blob[];
beforeEach(() => {
  blobs = [];
  vi.stubGlobal("URL", {
    ...URL,
    createObjectURL: (b: Blob) => {
      blobs.push(b);
      return "blob:x";
    },
    revokeObjectURL: vi.fn(),
  });
  HTMLAnchorElement.prototype.click = vi.fn();
});
afterEach(() => {
  vi.unstubAllGlobals();
  vi.mocked(downloadXlsx).mockClear();
});

async function csv(): Promise<string[]> {
  await userEvent.click(screen.getByTestId("download-csv-btn"));
  await waitFor(() => expect(blobs).toHaveLength(1));
  return (await blobs[0].text()).split("\n");
}

describe("a nested record in the grid", () => {
  it("is columns named by their path, a record that is null an empty cell in each", () => {
    render(<Grid />);
    expect(state.displayColumns).toEqual(["id", "contact.email", "contact.phone", "pets"]);
    expect(shown("contact.email")).toEqual(["ann@x.com", "null", "cy@x.com"]);
    expect(document.body.textContent).not.toContain("[object Object]");
  });

  it("filters, sorts and profiles by a path as by any column", async () => {
    render(<Grid />);
    await userEvent.type(screen.getByTestId("results-filter-contact.email"), "cy");
    expect(shown("id")).toEqual(["3"]);
    await userEvent.click(screen.getByTestId("clear-filters-btn"));
    await userEvent.click(screen.getByTestId("results-sort-contact.email"));
    await userEvent.click(screen.getByTestId("results-sort-contact.email"));
    expect(shown("contact.email").filter((v) => v !== "null")).toEqual(["cy@x.com", "ann@x.com"]);
    expect(state.valuesOf("contact.phone").map((v) => v.value)).toContain("1");
    const profile = state.profile.find((p) => p.col === "contact.email");
    expect([profile?.nullCount, profile?.max]).toEqual([1, "cy@x.com"]);
  });
});

describe("a list in the grid", () => {
  it("groups by a path and by its number of items, each group's row as wide as the table", () => {
    render(<Grid />);
    const groups = () =>
      state.pagedItems.flatMap((i) => (i.type === "group" ? [[i.value, i.count]] : []));
    act(() => state.toggleGroupBy("contact.email"));
    expect(groups()).toEqual([
      ["ann@x.com", 1],
      ["null", 1],
      ["cy@x.com", 1],
    ]);
    const wide = screen.getAllByRole("columnheader").length + 1; // the arrows' header is hidden
    for (const td of document.querySelectorAll("td[colspan]"))
      expect(td).toHaveAttribute("colspan", String(wide));
    act(() => state.toggleGroupBy("contact.email"));
    act(() => state.toggleGroupBy("pets"));
    expect(groups().map(([value]) => value)).toEqual(["1", "0", "2"]);
  });

  it("opens under its row, a list inside it the same way, and stays with its row when sorted", async () => {
    render(<Grid />);
    expect(shown("pets")).toEqual(["1 row", "0 rows", "2 rows"]);
    await userEvent.click(screen.getAllByTestId("nested-toggle")[0]);
    const pets = within(screen.getByTestId("nested-pets"));
    expect(pets.getByRole("cell", { name: "Rex" })).toBeInTheDocument();
    await userEvent.click(pets.getByTestId("nested-toggle"));
    const toys = within(screen.getByTestId("nested-pets.toys"));
    expect(toys.getAllByRole("cell").map((c) => c.textContent)).toEqual(["ball", "bone"]);
    await userEvent.click(screen.getByTestId("results-sort-id"));
    await userEvent.click(screen.getByTestId("results-sort-id"));
    expect(shown("id")).toEqual(["3", "2", "1"]);
    const rexRow = screen.getByTestId("nested-pets").closest("tr")?.previousElementSibling;
    expect(rexRow?.textContent).toContain("ann@x.com");
  });

  it("filters, sorts and profiles by its number of items, whatever type is declared for it", async () => {
    render(<Grid types={{ id: "integer", pets: "json" }} />);
    expect(state.columnKinds.pets).toBe("number");
    await userEvent.click(screen.getByTestId("results-sort-pets"));
    expect(shown("pets")).toEqual(["0 rows", "1 row", "2 rows"]);
    expect(state.valuesOf("pets").map((v) => v.value)).toEqual(["0", "1", "2"]);
    expect(state.profile.find((p) => p.col === "pets")?.max).toBe(2);
    await userEvent.type(screen.getByTestId("results-filter-pets"), ">1");
    expect(shown("id")).toEqual(["3"]);
  });
});

describe("a nested value in a file and a copy", () => {
  it("is a row per item of a list, the rest of the row repeated", async () => {
    render(<Grid />);
    expect(await csv()).toEqual([
      "id,contact.email,contact.phone,pets.name,pets.toys",
      "1,ann@x.com,1,Rex,ball",
      "1,ann@x.com,1,Rex,bone",
      "2,,,,",
      "3,cy@x.com,3,Tom,",
      "3,cy@x.com,3,Zoe,mouse",
    ]);
    await userEvent.click(screen.getByTestId("download-xlsx-btn"));
    await waitFor(() => expect(downloadXlsx).toHaveBeenCalledOnce());
    const [, columns, rows] = vi.mocked(downloadXlsx).mock.calls[0];
    expect(dataSheet(columns, rows)).toHaveLength(6);
  });
});

describe("columns whose names meet", () => {
  const labels = () => state.displayColumns.map(columnLabel);

  it("keeps the query's own contact.email beside the record's", async () => {
    const rows = [{ contact: { email: "in" }, "contact.email": "own" }];
    render(<Grid rows={rows} columns={["contact", "contact.email"]} />);
    expect(labels()).toEqual(["contact.email", "contact.email"]);
    expect(state.displayColumns.map((c) => state.displayRows[0][c])).toEqual(["in", "own"]);
    expect(await csv()).toEqual(["contact.email,contact.email", "in,own"]);
  });

  it("keeps the query's own pets.name beside a list's", async () => {
    const rows = [{ "pets.name": "own", pets: [PET("Rex"), PET("Tom")] }];
    render(<Grid rows={rows} columns={["pets.name", "pets"]} />);
    await userEvent.click(screen.getByTestId("nested-toggle"));
    expect(screen.getByRole("columnheader", { name: "name" })).toBeInTheDocument();
    expect(await csv()).toEqual(["pets.name,pets.name,pets.toys", "own,Rex,", "own,Tom,"]);
  });

  it("keeps two columns of one name, each with its whole path", () => {
    const keys = columnKeys(["contact", "contact"]);
    render(<Grid rows={[rowByKeys(keys, [{ email: "a" }, { email: "b" }])]} columns={keys} />);
    expect(labels()).toEqual(["contact.email", "contact.email"]);
    expect(shown(state.displayColumns[0])).toEqual(["a"]);
    expect(shown(state.displayColumns[1])).toEqual(["b"]);
  });
});

it("writes a nested value as JSON in a grid whose pages the server makes", () => {
  function Paged() {
    const grid = useResultsGrid(ROWS, ["id", "contact"], undefined, { hasMore: false });
    return <ResultsGrid grid={grid} totalRowCount={ROWS.length} />;
  }
  render(<Paged />);
  expect(screen.getByText('{"email":"ann@x.com","phone":"1"}')).toBeInTheDocument();
});
