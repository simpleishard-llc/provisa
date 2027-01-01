// Copyright (c) 2026 Kenneth Stott
// Canary: 9a4d2e71-6b3f-4c85-a1d7-5e8f0c2b9d46
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// The SQL explorer's Results tab reopens the same grid at full size in a 90% modal from its
// expand control, the way the Analyze tab does for a plan.
import { describe, it, expect, vi } from "vitest";
import { render, screen, waitFor, fireEvent } from "../test-utils/render";
import { ResultsPanel } from "../pages/sql/ResultsPanel";
import type { ResultsGridState } from "../pages/sql/useResultsGrid";

vi.mock("../pages/sql/ResultsGrid", () => ({
  ResultsGrid: () => <div data-testid="results-grid" />,
}));

const grid = { profile: [], handleDownloadProfile: vi.fn() } as unknown as ResultsGridState;

function renderResults(rows: Record<string, unknown>[], answered = false) {
  return render(
    <ResultsPanel
      resultTab="results"
      setResultTab={vi.fn()}
      running={false}
      resultError=""
      resultRows={rows}
      answered={answered}
      statements={[]}
      statementIndex={0}
      onStatement={vi.fn()}
      resultColumns={["id"]}
      grid={grid}
      errors={[]}
      history={[]}
      queryStats={null}
      analyzePlan={null}
      analyzeError=""
      sqlText="SELECT id FROM orders"
      setSqlText={vi.fn()}
      setRole={vi.fn()}
      editorViewRef={{ current: null }}
    />,
  );
}

describe("SQL explorer results expand", () => {
  it("reopens the grid at full size in a modal from the expand control", async () => {
    renderResults([{ id: 1 }]);
    expect(screen.getAllByTestId("results-grid")).toHaveLength(1);
    fireEvent.click(screen.getByTestId("results-expand"));
    await waitFor(() => expect(screen.getAllByTestId("results-grid")).toHaveLength(2));
    const dialog = await screen.findByRole("dialog");
    expect(dialog.querySelector('[data-testid="results-grid"]')).not.toBeNull();
    expect(screen.getByText("Results", { selector: "h2" })).toBeTruthy();
  });

  // What a tour's statement step tells a run with no rows by (demoTour.SQL_RESULT_EMPTY): the same
  // words are on a tab not yet run.
  it("marks an empty result as answered only once its statement has run", () => {
    renderResults([]);
    expect(screen.getByTestId("sql-results-empty")).not.toHaveAttribute("data-answered");
    renderResults([], true);
    expect(screen.getAllByTestId("sql-results-empty")[1]).toHaveAttribute("data-answered");
  });

  it("offers no expand control when there is nothing to show", () => {
    renderResults([]);
    expect(screen.queryByTestId("results-expand")).toBeNull();
  });
});

// REQ-2431: the profile's Download JSON floats over the profile table (the one hover bar), named in
// its tooltip, and no toolbar row holds it.
describe("SQL explorer profile commands", () => {
  it("floats Download JSON over the profile table", () => {
    const download = vi.fn();
    const profiled = {
      profile: [
        {
          col: "id",
          nullCount: 0,
          blankCount: 0,
          distinctCount: 1,
          constantValue: undefined,
          min: 1,
          max: 1,
          mean: 1,
          topValues: [],
        },
      ],
      handleDownloadProfile: download,
    } as unknown as ResultsGridState;
    render(
      <ResultsPanel
        resultTab="profile"
        setResultTab={vi.fn()}
        running={false}
        resultError=""
        resultRows={[{ id: 1 }]}
        statements={[]}
        statementIndex={0}
        onStatement={vi.fn()}
        resultColumns={["id"]}
        grid={profiled}
        errors={[]}
        history={[]}
        queryStats={null}
        analyzePlan={null}
        analyzeError=""
        sqlText="SELECT id FROM orders"
        setSqlText={vi.fn()}
        editorViewRef={{ current: null }}
        setRole={vi.fn()}
      />,
    );
    const button = screen.getByTestId("download-profile-btn");
    expect(button).toHaveAccessibleName("Download profile as JSON");
    expect(button.textContent).toBe("");
    const bar = button.closest(".hover-bar--row") as HTMLElement;
    expect(bar).not.toBeNull();
    expect(bar.parentElement).toHaveClass("hover-bar-host");
    expect(bar.parentElement!.querySelector("table")).not.toBeNull();
    fireEvent.click(button);
    expect(download).toHaveBeenCalled();
  });
});
