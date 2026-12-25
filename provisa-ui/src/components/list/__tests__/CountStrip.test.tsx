// Copyright (c) 2026 Kenneth Stott
// Canary: f3ea0c66-9935-4252-bc1e-dd49797705c5
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277 rule 12: the count strip above a management list. It always shows the total; a kind
// with a status shows one chip per status with its count, and a click filters the list to it
// through the URL; an optional trend line is a small SVG the strip draws itself.

import { describe, it, expect, vi } from "vitest";
import userEvent from "@testing-library/user-event";
import { useTranslation } from "react-i18next";
import { useLocation } from "react-router-dom";
import { render, screen, within } from "../../../test-utils/render";
import { CountStrip } from "../CountStrip";
import { statusNarrowing, useStatusFilter } from "../statusFilter";
import { shownBy } from "../leftOut";

interface Row {
  id: string;
  state: string;
}

const ROWS: Row[] = [
  { id: "a", state: "active" },
  { id: "b", state: "active" },
  { id: "c", state: "withdrawn" },
];

const STATUSES = [
  { value: "active", label: "Active" },
  { value: "withdrawn", label: "Withdrawn", color: "gray" },
  { value: "failing", label: "Failing", color: "red" },
];

describe("CountStrip", () => {
  it("shows the total, and no status chips for a kind without a status", () => {
    render(<CountStrip items={ROWS} testId="rows-counts" />);
    const strip = screen.getByTestId("rows-counts");
    expect(within(strip).getByTestId("rows-counts-total")).toHaveTextContent("3");
    expect(within(strip).queryAllByRole("checkbox")).toEqual([]);
  });

  it("counts each status in the order given, and shows no pill for a status no row has", () => {
    // REQ-2277 (amended 2026-12-20, A ZERO COUNT HIDES ITS FILTER).
    render(
      <CountStrip
        items={ROWS}
        status={{ of: (r) => r.state, values: STATUSES, active: "", onSelect: vi.fn() }}
        testId="rows-counts"
      />,
    );
    expect(screen.getByTestId("rows-counts-total")).toHaveTextContent("3");
    expect(screen.getByTestId("rows-counts-active")).toHaveTextContent("Active2");
    expect(screen.getByTestId("rows-counts-withdrawn")).toHaveTextContent("Withdrawn1");
    expect(screen.queryByTestId("rows-counts-failing")).not.toBeInTheDocument();
    const order = screen.getAllByRole("checkbox").map((c) => c.getAttribute("data-status"));
    expect(order).toEqual(["", "active", "withdrawn"]);
  });

  it("checks each of several statuses chosen; a click chooses that one alone", async () => {
    const onSelect = vi.fn();
    render(
      <CountStrip
        items={ROWS}
        status={{
          of: (r) => r.state,
          values: STATUSES,
          active: ["active", "failing"],
          onSelect,
        }}
        testId="rows-counts"
      />,
    );
    const checked = screen.getAllByRole("checkbox", { checked: true });
    expect(checked.map((c) => c.getAttribute("data-status"))).toEqual(["active", "failing"]);
    await userEvent.click(checked[0]);
    expect(onSelect).toHaveBeenCalledWith("active");
  });

  it("draws the flag pill after the statuses, hidden at zero unless on", async () => {
    const onChange = vi.fn();
    const strip = (count: number, on: boolean) => (
      <CountStrip
        items={ROWS}
        status={{ of: (r) => r.state, values: STATUSES, active: "", onSelect: vi.fn() }}
        flag={{ name: "to-review", label: "To review", count, on, onChange }}
        testId="rows-counts"
      />
    );
    const { rerender } = render(strip(2, false));
    expect(screen.getByTestId("rows-counts-to-review")).toHaveTextContent("To review2");
    const pill = screen.getAllByRole("checkbox").at(-1)!;
    expect(pill).toHaveAccessibleName(/To review/);
    await userEvent.click(pill);
    expect(onChange).toHaveBeenCalledWith(true);
    rerender(strip(0, false));
    expect(screen.queryByTestId("rows-counts-to-review")).toBeNull();
    rerender(strip(0, true));
    expect(screen.getByTestId("rows-counts-to-review")).toHaveTextContent("To review0");
  });

  it("keeps the selected status's pill at zero, and brings a pill back when its count rises", () => {
    const status = { of: (r: Row) => r.state, values: STATUSES, onSelect: vi.fn() };
    const { rerender } = render(
      <CountStrip items={ROWS} status={{ ...status, active: "failing" }} testId="rows-counts" />,
    );
    expect(screen.getByTestId("rows-counts-failing")).toHaveTextContent("Failing0");
    expect(screen.getByRole("checkbox", { name: /Failing/ })).toBeChecked();
    rerender(<CountStrip items={ROWS} status={{ ...status, active: "" }} testId="rows-counts" />);
    expect(screen.queryByTestId("rows-counts-failing")).not.toBeInTheDocument();
    rerender(
      <CountStrip
        items={[...ROWS, { id: "d", state: "failing" }]}
        status={{ ...status, active: "" }}
        testId="rows-counts"
      />,
    );
    expect(screen.getByTestId("rows-counts-failing")).toHaveTextContent("Failing1");
  });

  it("selects a status on a click, and clears it on a second click or on All", async () => {
    const onSelect = vi.fn();
    const { rerender } = render(
      <CountStrip
        items={ROWS}
        status={{ of: (r) => r.state, values: STATUSES, active: "", onSelect }}
        testId="rows-counts"
      />,
    );
    expect(screen.getByRole("checkbox", { name: /All/ })).toBeChecked();
    await userEvent.click(screen.getByRole("checkbox", { name: /Withdrawn/ }));
    expect(onSelect).toHaveBeenLastCalledWith("withdrawn");

    rerender(
      <CountStrip
        items={ROWS}
        status={{ of: (r) => r.state, values: STATUSES, active: "withdrawn", onSelect }}
        testId="rows-counts"
      />,
    );
    expect(screen.getByRole("checkbox", { name: /Withdrawn/ })).toBeChecked();
    expect(screen.getByRole("checkbox", { name: /All/ })).not.toBeChecked();
    await userEvent.click(screen.getByRole("checkbox", { name: /Withdrawn/ }));
    expect(onSelect).toHaveBeenLastCalledWith("");
    await userEvent.click(screen.getByRole("checkbox", { name: /All/ }));
    expect(onSelect).toHaveBeenLastCalledWith("");
  });

  it("draws a trend line from two or more points, inside its box", () => {
    render(<CountStrip items={ROWS} trend={[1, 4, 2, 8]} testId="rows-counts" />);
    const line = screen.getByTestId("rows-counts-trend");
    expect(line.tagName.toLowerCase()).toBe("svg");
    const points = line
      .querySelector("polyline")!
      .getAttribute("points")!
      .split(" ")
      .map((p) => p.split(",").map(Number));
    expect(points).toHaveLength(4);
    const [w, h] = (line.getAttribute("viewBox") ?? "").split(" ").slice(2).map(Number);
    for (const [x, y] of points) {
      expect(x).toBeGreaterThanOrEqual(0);
      expect(x).toBeLessThanOrEqual(w);
      expect(y).toBeGreaterThanOrEqual(0);
      expect(y).toBeLessThanOrEqual(h);
    }
    // The highest point is drawn highest (smallest y), the lowest lowest.
    expect(points[3][1]).toBeLessThan(points[0][1]);
  });

  it("draws no trend line from fewer than two points", () => {
    render(<CountStrip items={ROWS} trend={[5]} testId="rows-counts" />);
    expect(screen.queryByTestId("rows-counts-trend")).not.toBeInTheDocument();
  });
});

/** A list under the strip, filtered by the status in the URL, as a page draws it. */
function Page() {
  const { t } = useTranslation();
  const [status, setStatus] = useStatusFilter();
  const location = useLocation();
  const narrowed = statusNarrowing<Row>(
    t,
    status,
    (r) => r.state,
    () => setStatus(""),
  );
  const shown = shownBy(ROWS, [narrowed]);
  return (
    <>
      <CountStrip
        items={ROWS}
        status={{ of: (r) => r.state, values: STATUSES, active: status, onSelect: setStatus }}
        testId="rows-counts"
      />
      <ul data-testid="rows">
        {shown.map((r) => (
          <li key={r.id}>{r.id}</li>
        ))}
      </ul>
      <output data-testid="search">{location.search}</output>
    </>
  );
}

describe("a status chip filters the list through the URL", () => {
  it("narrows the rows to the chip's status, and names it in the URL", async () => {
    render(<Page />);
    expect(screen.getByTestId("rows").children).toHaveLength(3);
    await userEvent.click(screen.getByRole("checkbox", { name: /Withdrawn/ }));
    expect(screen.getByTestId("rows")).toHaveTextContent(/^c$/);
    expect(screen.getByTestId("search")).toHaveTextContent("?status=withdrawn");
    await userEvent.click(screen.getByRole("checkbox", { name: /All/ }));
    expect(screen.getByTestId("rows").children).toHaveLength(3);
    expect(screen.getByTestId("search")).toBeEmptyDOMElement();
  });

  it("opens filtered by a link that names the status", () => {
    render(<Page />, { initialEntries: ["/?status=active"] });
    expect(screen.getByTestId("rows")).toHaveTextContent(/^ab$/);
    expect(screen.getByRole("checkbox", { name: /Active/ })).toBeChecked();
  });
});
