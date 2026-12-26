// Copyright (c) 2026 Kenneth Stott
// Canary: 1bfcde6f-e2be-49c1-bf65-ad55c858945a
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2430: Polly reshapes a result on the grid's own controls. Each control a reader sets by hand
// (a column's filter, the sort, grouping, page size, Clear filters) is reachable by her screen
// actions by test id, none asks the reader to confirm a change, and read_screen reports each
// column's type, the sort and grouping in force, and whether the rows held are a sample -- never
// a row's values.

import { beforeEach, describe, expect, it, vi } from "vitest";
import { act } from "@testing-library/react";
import { render, screen } from "../../../test-utils/render";
import { ResultsGrid } from "../ResultsGrid";
import { useResultsGrid } from "../useResultsGrid";
import { readScreen, type Screen, type ScreenSample } from "../../../mcp/screenState";
import { runUiActions, type UiAction } from "../../../mcp/uiActions";
import { resetDataAddresses } from "../../../lib/dataAddress";

const ROWS = [
  { pet: "Rex", price: 1500 },
  { pet: "Tom", price: 800 },
  { pet: "Kit", price: 2500 },
  { pet: "Bo", price: 300 },
];
const COLS = ["pet", "price"];

function Harness({ sample = null }: { sample?: ScreenSample | null }) {
  const grid = useResultsGrid(ROWS, COLS, undefined, undefined, {
    pet: "varchar",
    price: "decimal(10,2)",
  });
  return (
    <ResultsGrid
      grid={grid}
      totalRowCount={ROWS.length}
      rowsPartial={sample !== null}
      rowsSample={sample}
    />
  );
}

const ctx = () => ({ confirm: vi.fn(async () => true), paceMs: 0, waitMs: 500 });

async function run(actions: UiAction[]) {
  const c = ctx();
  let out: Awaited<ReturnType<typeof runUiActions>> | undefined;
  await act(async () => {
    out = await runUiActions(actions, c);
  });
  expect(out!.steps.at(-1)).not.toMatch(/^Could not|declined|no element/);
  expect(out!.success).toBe(true);
  expect(c.confirm).not.toHaveBeenCalled();
}

async function grid() {
  const s = (await readScreen(500)) as Screen;
  expect(s.results).toHaveLength(1);
  return s.results[0];
}

const pets = () =>
  [...document.querySelectorAll("tbody tr")].map((tr) => tr.querySelector("td")?.textContent);

beforeEach(() => {
  resetDataAddresses();
  HTMLElement.prototype.checkVisibility = () => true;
  window.history.pushState({}, "", "/reports");
});

describe("Polly on the results grid", () => {
  it("filters price over 1000 and sorts it descending on the grid's own controls", async () => {
    render(<Harness />);
    await run([{ do: "fill", target: { testId: "results-filter-price" }, value: ">1000" }]);
    expect(pets()).toEqual(["Rex", "Kit"]);
    await run([{ do: "press", target: { testId: "results-sort-price" } }]);
    expect((await grid()).sort).toEqual([{ column: "price", dir: "asc" }]);
    await run([{ do: "press", target: { testId: "results-sort-price" } }]);
    expect((await grid()).sort).toEqual([{ column: "price", dir: "desc" }]);
    expect(pets()).toEqual(["Kit", "Rex"]);
    expect(screen.getByTestId("results-sort-price").closest("th")?.getAttribute("aria-sort")).toBe(
      "descending",
    );
    // Clear filters undoes it as it undoes a filter typed by hand.
    await run([{ do: "press", target: { testId: "clear-filters-btn" } }]);
    expect(pets()).toEqual(["Kit", "Rex", "Tom", "Bo"]);
  });

  it("names the sort control so it can be reached by role and name too", async () => {
    render(<Harness />);
    await run([{ do: "press", target: { role: "button", name: "Sort by pet" } }]);
    expect((await grid()).sort).toEqual([{ column: "pet", dir: "asc" }]);
  });

  it("applies a column's filter menu without asking the reader to confirm", async () => {
    render(<Harness />);
    await run([
      { do: "press", target: { testId: "col-filter-price-btn" } },
      { do: "choose", target: { testId: "col-filter-price-op" }, option: ">" },
      { do: "fill", target: { testId: "col-filter-price-a" }, value: "1000" },
      { do: "press", target: { testId: "col-filter-price-apply" } },
    ]);
    expect(pets()).toEqual(["Rex", "Kit"]);
  });

  it("asks no one to confirm a grid press on a page that declares every press a change", async () => {
    // /odata's presses are all declared changes (chat.py _left_to_run); the grid's mark decides.
    render(<Harness />);
    await run([
      { do: "press", target: { testId: "results-sort-price" }, changes: true },
      { do: "press", target: { testId: "results-group-pet" }, changes: true },
      { do: "press", target: { testId: "clear-filters-btn" }, changes: true },
    ]);
    expect((await grid()).sort).toEqual([{ column: "price", dir: "asc" }]);
  });

  it("groups by a column and reports the grouping", async () => {
    render(<Harness />);
    await run([{ do: "press", target: { testId: "results-group-pet" } }]);
    expect((await grid()).groupBy).toEqual(["pet"]);
  });

  it("chooses the page size", async () => {
    render(<Harness />);
    await run([{ do: "choose", target: { testId: "page-size-select" }, option: "50" }]);
    expect(screen.getByTestId("page-size-select")).toHaveProperty("value", "50");
  });

  it("reports each column's type and whether the rows held are a sample, never the rows", async () => {
    render(<Harness sample={{ mode: "first", rows: 4 }} />);
    const g = await grid();
    expect(g).toEqual({
      columns: ["pet", "price"],
      types: ["text", "number"],
      rows: 4,
      partial: true,
      sample: { mode: "first", rows: 4 },
      sort: [],
      groupBy: [],
    });
    expect(JSON.stringify(g)).not.toContain("Rex");
  });

  it("keeps the filter menu's list of row values out of read_screen", async () => {
    render(<Harness />);
    await run([
      { do: "press", target: { testId: "col-filter-pet-btn" } },
      { do: "choose", target: { testId: "col-filter-pet-op" }, option: "is one of" },
    ]);
    expect(screen.getByTestId("col-filter-pet-value-Rex")).toBeTruthy();
    const s = (await readScreen(500)) as Screen;
    expect(JSON.stringify(s)).not.toContain("Rex");
  });
});
