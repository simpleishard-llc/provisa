// Copyright (c) 2026 Kenneth Stott
// Canary: 07d9279d-0ea2-4c67-a975-7ece9c6954c2
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2427: an answer's table sorts and groups as the SQL results grid does and has its copy and
// download commands. It has no filters: narrowing an answer is a follow-up question.

import { expect, it, vi } from "vitest";
import userEvent from "@testing-library/user-event";
import { render, screen, waitFor, within } from "../../../test-utils/render";
import { downloadXlsx } from "../../sql/exportXlsx";
import { ResultTable } from "../ResultTable";

vi.mock("../../sql/exportXlsx", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../sql/exportXlsx")>()),
  downloadXlsx: vi.fn(async () => undefined),
}));

const STOCK = {
  columns: ["name", "species", "price"],
  rows: [
    { name: "Rex", species: "dog", price: "80.00" },
    { name: "Tom", species: "cat", price: "120.50" },
    { name: "Ace", species: "dog", price: "9.00" },
  ],
};
const names = () =>
  screen
    .getAllByRole("row")
    .slice(1)
    .map((r) => r.firstElementChild!.textContent);
const press = (testId: string) => userEvent.click(screen.getByTestId(testId));

it("sorts by a column, a decimal by its value: up, down, then as it came", async () => {
  render(<ResultTable result={STOCK} />);
  const header = () => screen.getByRole("columnheader", { name: /price/i });
  await press("results-sort-price");
  expect(names()).toEqual(["Ace", "Rex", "Tom"]);
  expect(header()).toHaveAttribute("aria-sort", "ascending");
  await press("results-sort-price");
  expect(names()).toEqual(["Tom", "Rex", "Ace"]);
  await press("results-sort-price");
  expect(names()).toEqual(["Rex", "Tom", "Ace"]);
  expect(header()).not.toHaveAttribute("aria-sort");
});

it("groups by a column under headers that fold, and has no filters", async () => {
  render(<ResultTable result={STOCK} />);
  await press("results-group-species");
  expect(names()).toEqual(["species:dog(2)", "Rex", "Ace", "species:cat(1)", "Tom"]);
  await press("group-row-species-dog");
  expect(names()).toEqual(["species:dog(2)", "species:cat(1)", "Tom"]);
  expect(screen.queryByRole("textbox")).not.toBeInTheDocument();
});

it("copies its rows as they are ordered, from a strip shown on hover", async () => {
  const user = userEvent.setup();
  const wrote = vi.spyOn(navigator.clipboard, "writeText").mockResolvedValue();
  render(<ResultTable result={STOCK} />);
  const bar = screen.getByRole("toolbar", { name: "Results commands" });
  expect(bar).toHaveClass("hover-bar");
  expect(bar.parentElement).toHaveClass("hover-bar-host");
  await user.click(screen.getByTestId("results-sort-name"));
  await user.click(within(bar).getByRole("button", { name: "Copy" }));
  expect(wrote).toHaveBeenCalledWith(
    "name\tspecies\tprice\nAce\tdog\t9.00\nRex\tdog\t80.00\nTom\tcat\t120.50",
  );
  expect(within(bar).getByRole("button", { name: "Download CSV" })).toBeEnabled();
  expect(within(bar).getByRole("button", { name: "Download XLSX" })).toBeEnabled();
});

it("sorts every row of a long answer, and pages them", async () => {
  const rows = Array.from({ length: 120 }, (_, rank) => ({ name: `pet ${rank}`, rank }));
  render(<ResultTable result={{ columns: ["name", "rank"], rows }} />);
  await press("results-sort-rank");
  await press("results-sort-rank");
  expect(names()).toHaveLength(50);
  expect(names()[0]).toBe("pet 119");
  await userEvent.click(screen.getByRole("button", { name: "3" }));
  expect(names().at(-1)).toBe("pet 0");
});

/** Rex has two inquiries, Ace ten: as text "10" and Ace's first item sort before Rex's. */
const NESTED = {
  columns: ["id", "pet"],
  rows: [
    {
      id: 1,
      pet: { name: "Rex", asks: [{ n: 9, by: { name: "Kim" }, tags: ["a", "b"] }, { n: 8 }] },
    },
    { id: 2, pet: { name: "Ace", asks: Array.from({ length: 10 }, (_, n) => ({ n })) } },
    { id: 3, pet: { name: "Tom", asks: [] } },
  ],
};
const ids = () => screen.getAllByRole("cell", { name: /^[123]$/ }).map((c) => c.textContent);
const rowOf = (name: string) => screen.getByRole("cell", { name }).closest("tr")!;
const expand = (name: string) =>
  userEvent.click(within(rowOf(name)).getByRole("button", { name: "Expand" }));

it("draws a record as columns and a list as its count, opened under its row at every depth", async () => {
  render(<ResultTable result={NESTED} />);
  expect(screen.getByTestId("results-sort-pet.name")).toBeInTheDocument();
  expect(within(rowOf("Rex")).getByText("2 rows")).toBeInTheDocument();
  expect(within(rowOf("Tom")).queryByRole("button")).not.toBeInTheDocument();
  await expand("Rex");
  const asks = within(screen.getByTestId("nested-pet.asks"));
  expect(asks.getAllByRole("columnheader").map((h) => h.textContent)).toEqual([
    "n",
    "by.name",
    "tags",
  ]);
  await expand("Kim");
  const tags = within(screen.getByTestId("nested-pet.asks.tags"));
  expect(tags.getAllByRole("cell").map((c) => c.textContent)).toEqual(["a", "b"]);
});

it("sorts a list by its number of items, and an open row stays the open one", async () => {
  render(<ResultTable result={NESTED} />);
  await expand("Rex");
  await press("results-sort-pet.asks");
  await press("results-sort-pet.asks");
  expect(ids()[0]).toBe("2");
  expect(screen.getByTestId("nested-pet.asks").closest("tr")!.previousElementSibling).toBe(
    rowOf("Rex"),
  );
  await press("results-sort-pet.asks");
  await press("results-sort-pet.asks");
  expect(rowOf("Tom").compareDocumentPosition(rowOf("Rex"))).toBe(4);
  expect(rowOf("Rex").compareDocumentPosition(rowOf("Ace"))).toBe(4);
});

it("groups by a list's number of items, under headers as wide as the table", async () => {
  render(<ResultTable result={NESTED} />);
  await press("results-group-pet.asks");
  const header = screen.getByTestId("group-row-pet.asks-10");
  expect(header.firstElementChild).toHaveAttribute(
    "colspan",
    String(screen.getAllByRole("columnheader", { hidden: true }).length),
  );
});

it("shows another answer's rows closed", async () => {
  const { rerender } = render(<ResultTable result={NESTED} />);
  await expand("Rex");
  rerender(<ResultTable result={structuredClone(NESTED)} />);
  expect(screen.queryByTestId("nested-pet.asks")).not.toBeInTheDocument();
});

it("copies and writes a row per list item, the parent's values on each", async () => {
  const user = userEvent.setup();
  const wrote = vi.spyOn(navigator.clipboard, "writeText").mockResolvedValue();
  const made: Blob[] = [];
  vi.stubGlobal(
    "URL",
    Object.assign(URL, {
      createObjectURL: (b: Blob) => (made.push(b), "blob:x"),
      revokeObjectURL: () => {},
    }),
  );
  const result = {
    columns: ["id", "pet"],
    rows: [
      { id: 2, pet: { name: "Tom", tags: [] } },
      { id: 1, pet: { name: "Rex", tags: ["a", "b"] } },
    ],
  };
  render(
    <ResultTable result={result} madeBy={{ statement: "q", total_rows: 9, truncated: true }} />,
  );
  await user.click(screen.getByTestId("results-sort-id"));
  await user.click(screen.getByRole("button", { name: "Copy" }));
  expect(wrote).toHaveBeenCalledWith("id\tpet.name\tpet.tags\n1\tRex\ta\n1\tRex\tb\n2\tTom\t");
  await user.click(screen.getByRole("button", { name: "Download CSV" }));
  await waitFor(() => expect(made).toHaveLength(1));
  expect(await made[0].text()).toBe("id,pet.name,pet.tags\n1,Rex,a\n1,Rex,b\n2,Tom,");
  await user.click(screen.getByRole("button", { name: "Download XLSX" }));
  await waitFor(() => expect(downloadXlsx).toHaveBeenCalled());
  const [, columns, rows, provenance] = vi.mocked(downloadXlsx).mock.calls[0];
  expect(columns).toEqual(["id", "pet.name", "pet.tags"]);
  expect(rows.map((r) => [r.id, r["pet.tags"]])).toEqual([
    [1, "a"],
    [1, "b"],
    [2, undefined],
  ]);
  // The part it is of the answer is counted in the answer's rows, not the file's.
  expect(provenance.map((p) => p.value)).toContainEqual(expect.stringMatching(/\b2\b.*\b9\b/));
});
