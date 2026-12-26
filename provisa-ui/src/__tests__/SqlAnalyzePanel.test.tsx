// Copyright (c) 2026 Kenneth Stott
// Canary: 978e8581-2d76-405c-bd39-84fc1a6cdfe3
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1519: Analyze shows the engine's plan for the routed statement AND the Provisa rewrites
// that produced it — the optimizations are what the engine plan cannot say.
import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, waitFor, fireEvent } from "../test-utils/render";
import { ResultsPanel } from "../pages/sql/ResultsPanel";
import type { ResultsGridState } from "../pages/sql/useResultsGrid";
import type { ExplainResponse } from "../api/admin";

const renderChart = vi.fn(async (id: string, chart: string) => ({
  svg: `<svg viewBox="0 0 200 400" data-testid="${id}" data-chart="${chart.split("\n")[0]}"></svg>`,
}));

const parseChart = vi.fn(async (_chart: string) => ({ diagramType: "flowchart-v2" }));

vi.mock("mermaid", () => ({
  default: {
    initialize: vi.fn(),
    parse: (chart: string) => parseChart(chart),
    render: (id: string, chart: string) => renderChart(id, chart),
  },
}));

vi.mock("../pages/sql/ResultsGrid", () => ({
  ResultsGrid: () => null,
}));

const grid = { profile: [], handleDownloadProfile: vi.fn() } as unknown as ResultsGridState;

const PLAN: ExplainResponse = {
  route: "DIRECT",
  route_reason: "single source",
  dialect: "postgres",
  analyzed: false,
  sources: ["orders"],
  optimizations: ["hot-table inline: currencies"],
  sql: "EXPLAIN (FORMAT JSON) SELECT id FROM orders",
  // REQ-1322: the statement references no metric, so there is no semantic expansion to report.
  semantic_sql: null,
  plan: [
    {
      op: "Hash Join",
      detail: { "Hash Cond": "o.cur = c.code" },
      rows: 120,
      cost: 44.5,
      actual_ms: null,
      children: [
        { op: "Seq Scan orders", detail: {}, rows: 120, cost: 12.5, actual_ms: null, children: [] },
      ],
    },
  ],
  mermaid: 'flowchart TD\n  route{{"DIRECT route"}}\n  n0["Hash Join"] --> route',
};

function renderAnalyze(analyzePlan: ExplainResponse | null, analyzeError = "") {
  return render(
    <ResultsPanel
      resultTab="analyze"
      setResultTab={vi.fn()}
      running={false}
      resultError=""
      resultRows={[]}
      statements={[]}
      statementIndex={0}
      onStatement={vi.fn()}
      resultColumns={[]}
      grid={grid}
      errors={[]}
      history={[]}
      queryStats={null}
      analyzePlan={analyzePlan}
      analyzeError={analyzeError}
      sqlText="SELECT id FROM orders"
      setSqlText={vi.fn()}
      setRole={vi.fn()}
      editorViewRef={{ current: null }}
    />,
  );
}

describe("SQL analyze panel", () => {
  beforeEach(() => {
    renderChart.mockClear();
    parseChart.mockClear();
  });

  it("draws the plan tree and lists every operator under its parent", async () => {
    renderAnalyze(PLAN);
    await waitFor(() => expect(renderChart).toHaveBeenCalledTimes(1));
    expect(renderChart.mock.calls[0][1]).toContain("flowchart TD");
    const panes = await screen.findByTestId("analyze-panes");
    const [listPane, resizer, diagramPane] = Array.from(panes.children);
    expect(resizer.getAttribute("role")).toBe("separator");
    expect(diagramPane.querySelector(".stats-mermaid")).not.toBeNull();
    expect(listPane.querySelector("table")).not.toBeNull();
    await screen.findByText("Hash Join");
    await screen.findByText("Seq Scan orders");
    expect(screen.getByText("44.5")).not.toBeNull();
  });

  it("names the Provisa optimizations the engine plan cannot show", async () => {
    renderAnalyze(PLAN);
    await screen.findByText("hot-table inline: currencies");
  });

  it("shows measured timings instead of cost once the statement was run", async () => {
    renderAnalyze({
      ...PLAN,
      analyzed: true,
      plan: [
        { op: "Seq Scan orders", detail: {}, rows: 120, cost: 12.5, actual_ms: 3.5, children: [] },
      ],
    });
    await screen.findByText("3.5");
    expect(screen.queryByText("12.5")).toBeNull();
  });

  it("resizes the panes by dragging the rule between them", async () => {
    renderAnalyze(PLAN);
    const panes = await screen.findByTestId("analyze-panes");
    const [listPane] = Array.from(panes.children) as HTMLElement[];
    expect(listPane.style.flex).toBe("0 0 50%");
    panes.getBoundingClientRect = () => ({ left: 0, right: 400, width: 400 }) as unknown as DOMRect;
    fireEvent.mouseDown(screen.getByTestId("analyze-resizer"));
    fireEvent.mouseMove(document, { clientX: 300 });
    fireEvent.mouseUp(document);
    expect(listPane.style.flex).toBe("0 0 75%");
  });

  it("reopens the same two panes at full size from the expand control", async () => {
    renderAnalyze(PLAN);
    await screen.findByTestId("analyze-panes");
    fireEvent.click(screen.getByTestId("analyze-expand"));
    await waitFor(() => expect(screen.getAllByTestId("analyze-panes")).toHaveLength(2));
    const dialog = await screen.findByRole("dialog");
    expect(dialog.querySelector("table")).not.toBeNull();
    expect(dialog.querySelector(".stats-mermaid")).not.toBeNull();
  });

  it("reports a chart Mermaid cannot parse in the diagram pane, the rest of the panel intact", async () => {
    const before = document.body.childElementCount;
    parseChart.mockRejectedValueOnce(
      new Error("Parse error on line 3: Expecting 'SQE', got 'STR'"),
    );
    renderAnalyze(PLAN);
    const box = await screen.findByTestId("mermaid-error");
    expect(box.textContent).toContain("Diagram unavailable");
    expect(box.querySelector("pre")?.textContent).toBe(
      "Parse error on line 3: Expecting 'SQE', got 'STR'",
    );
    const panes = screen.getByTestId("analyze-panes");
    const [listPane, , diagramPane] = Array.from(panes.children);
    expect(diagramPane.contains(box)).toBe(true);
    expect(listPane.querySelector("table")).not.toBeNull();
    expect(screen.getByText("Seq Scan orders")).not.toBeNull();
    expect(screen.getByText("hot-table inline: currencies")).not.toBeNull();
    expect(renderChart).not.toHaveBeenCalled();
    expect(document.body.childElementCount).toBe(before + 1);
  });

  it("caps a deep plan's indent and names each deeper row's depth", async () => {
    let deep: ExplainResponse["plan"][number] = {
      op: "SEQ_SCAN depth 12",
      detail: {},
      rows: 1,
      cost: null,
      actual_ms: null,
      children: [],
    };
    for (let d = 11; d >= 0; d--) {
      deep = {
        op: `LEFT_DELIM_JOIN depth ${d}`,
        detail: {},
        rows: 1,
        cost: null,
        actual_ms: null,
        children: [deep],
      };
    }
    renderAnalyze({ ...PLAN, plan: [deep] });
    await screen.findByText("LEFT_DELIM_JOIN depth 0");
    const opCell = (op: string) =>
      Array.from(document.querySelectorAll("td")).find((td) =>
        td.textContent?.endsWith(op),
      ) as HTMLElement;
    const cell = opCell("SEQ_SCAN depth 12");
    const eight = opCell("LEFT_DELIM_JOIN depth 8");
    expect(cell.style.paddingInlineStart).toBe(eight.style.paddingInlineStart);
    expect(cell.textContent).toBe("↳12SEQ_SCAN depth 12");
    expect(eight.querySelector('[data-testid="analyze-depth"]')).toBeNull();
    expect(screen.getAllByTestId("analyze-depth").map((e) => e.textContent)).toEqual([
      "↳9",
      "↳10",
      "↳11",
      "↳12",
    ]);
  });

  it("shows the refusal when the server would not describe the statement", async () => {
    renderAnalyze(null, "EXPLAIN is only supported for read statements");
    await screen.findByTestId("analyze-error");
    expect(renderChart).not.toHaveBeenCalled();
  });
});
