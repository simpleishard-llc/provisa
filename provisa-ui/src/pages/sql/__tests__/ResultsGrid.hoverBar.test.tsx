// Copyright (c) 2026 Kenneth Stott
// Canary: 3f8a1c27-6b4e-4d92-9e05-a7c2d18b4f6e
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2431: the result grid's Copy, Download CSV and Download XLSX are icon buttons floating over
// the grid's top-right corner (the one HoverBar), each named in its tooltip, and no toolbar row
// holds them. How the bar shows (hover, focus-within, touch) is hover-bar.css, tested with it.

import { describe, it, expect } from "vitest";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { render, screen, within } from "../../../test-utils/render";
import { ResultsGrid } from "../ResultsGrid";
import { useResultsGrid } from "../useResultsGrid";

function Grid() {
  const grid = useResultsGrid([{ id: 1 }, { id: 2 }], ["id"]);
  return <ResultsGrid grid={grid} totalRowCount={2} />;
}

const COMMANDS = [
  ["copy-results-btn", "Copy"],
  ["download-csv-btn", "Download CSV"],
  ["download-xlsx-btn", "Download XLSX"],
] as const;

describe("the result grid's commands", () => {
  it("float over the grid as named icon buttons, in the shared hover bar", () => {
    render(<Grid />);
    const bar = screen.getByRole("toolbar", { name: "Results commands" });
    expect(bar).toHaveClass("hover-bar", "hover-bar--row");
    for (const [testId, name] of COMMANDS) {
      const button = within(bar).getByTestId(testId);
      expect(button).toHaveAccessibleName(name);
      expect(button.textContent).toBe("");
      expect(button.querySelector("svg")).not.toBeNull();
    }
  });

  it("float over the grid's rows, not on a toolbar row", () => {
    render(<Grid />);
    const bar = screen.getByRole("toolbar", { name: "Results commands" });
    const host = bar.parentElement!;
    expect(host).toHaveClass("hover-bar-host");
    expect(within(host).getByRole("table")).toBeInTheDocument();
    // The row above the grid keeps its own controls (Clear filters, rows per page) and none of these.
    const row = screen.getByTestId("results-grid-head");
    for (const [testId] of COMMANDS) expect(within(row).queryByTestId(testId)).toBeNull();
  });

  it("keep the last column's title clear of them", () => {
    render(<Grid />);
    const bar = screen.getByRole("toolbar", { name: "Results commands" });
    expect(bar.parentElement).toHaveClass("results-grid-host");
    const app = readFileSync(resolve(__dirname, "../../../App.css"), "utf8");
    expect(app).toMatch(
      /\.results-grid-host \.sql-results-table thead th:last-child \.th-label \{\s*padding-inline-end: calc\(3 \* var\(--hover-bar-button\)/,
    );
  });

  it("can be reached by Tab", () => {
    render(<Grid />);
    for (const [testId] of COMMANDS)
      expect(screen.getByTestId(testId)).not.toHaveAttribute("tabindex", "-1");
  });
});
