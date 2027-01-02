// Copyright (c) 2026 Kenneth Stott
// Canary: 5e3f8aef-a9ec-449e-8a9c-6f9800b2da83
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2174 (amended 2026-12-05, PARAMETERIZED TABLES IN GRAPHS): the ontology and product graphs
// leave parameterized tables out by default, with their columns, and say how many they hid; the
// Include parameterized tables checkbox beside the hop control draws them, the choice is kept in
// the browser, and a graph centred on a parameterized table always draws it.

import { beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "../../../test-utils/render";
import type { GraphData } from "../graphModel";
import type { ListedTable } from "../../../types/admin";

type Calls = Record<string, ReturnType<typeof vi.fn>>;
const made = vi.hoisted(() => ({ scenes: [] as Calls[] }));
vi.mock("../graphScene", () => ({
  GraphScene: class {
    constructor() {
      const calls: Calls = {};
      for (const m of [
        "setTheme",
        "setRotate",
        "setGrid",
        "dispose",
        "resetView",
        "setHover",
        "setData",
        "setSelected",
        "focus",
        "setFlat",
        "setArcs",
        "watchView",
        "readerView",
        "showView",
      ])
        calls[m] = vi.fn();
      Object.assign(this, calls);
      made.scenes.push(calls);
    }
  },
}));

// The ERD's graph, a stand-in rendering its header row: only its Include box is read here.
vi.mock("../../provisa-graph/ProvisaGraph", () => ({
  ProvisaGraph: ({ header }: { header: React.ReactNode }) => <div>{header}</div>,
}));

import { GraphExplorer } from "../GraphExplorer";
import { ErdPanelAt } from "../../../test-utils/ErdPanelAt";
import { ONTOLOGY_SCOPE, withoutParameterized } from "../graphModel";
import { glossaryGraph, type TermRow } from "../ontologyData";

// Table 11 has a parameter column (REQ-1986's mark): its parameters are read with it.
const ref = (table: number, column: string, parameters: string[] = []) => ({
  columnKey: `${table}:${column}`,
  columnName: column,
  tableId: table,
  tableName: `t${table}`,
  domainId: "sales",
  registeredTable: {
    id: table,
    tableColumns:
      parameters.length === 0
        ? null
        : parameters.map((p) => ({ columnKey: p, parameterOpaque: true })),
  },
});
const term = (id: number, name: string, refs: ReturnType<typeof ref>[]): TermRow => ({
  id,
  name,
  definition: null,
  refCount: 0,
  deprecated: false,
  retired: false,
  status: "approved",
  grounding: "grounded",
  domains: [{ domainId: "sales" }],
  refs,
});
const data: GraphData = glossaryGraph(
  [term(1, "Customer", [ref(10, "email")]), term(2, "Weather", [ref(11, "temp", ["11:_nf_city"])])],
  [{ id: 1, fromTermId: 2, toTermId: 1, relType: "RELATED_TO" }],
);

const lastDrawn = () => made.scenes[0].setData.mock.lastCall?.[0] as GraphData;
const drawnOf = (type: string) =>
  lastDrawn()
    .nodes.filter((n) => n.type === type)
    .map((n) => n.id)
    .sort();

function open(focus: string | null = null) {
  return render(
    <GraphExplorer
      data={data}
      scope={ONTOLOGY_SCOPE}
      preset="ontology"
      focus={focus}
      depth={2}
      settingsKey={{ kind: "ontology", subject: null }}
      exportName="ontology"
      testId="x"
    />,
  );
}

beforeEach(() => {
  made.scenes.length = 0;
});

describe("REQ-2174: graphs and parameterized tables", () => {
  it("marks a table read with a parameter as parameterized", () => {
    const t11 = data.nodes.find((n) => n.id === "t:11");
    const t10 = data.nodes.find((n) => n.id === "t:10");
    expect(t11?.parameterized).toBe(true);
    expect(t10?.parameterized).toBeUndefined();
  });

  it("leaves them out by default, with their columns, and says how many", async () => {
    open();
    await waitFor(() => expect(made.scenes).toHaveLength(1));
    expect(drawnOf("table")).toEqual(["t:10"]);
    expect(drawnOf("column")).toEqual(["c:10:email"]);
    expect((screen.getByTestId("x-include-parameterized") as HTMLInputElement).checked).toBe(false);
    expect(screen.getByTestId("x-include-parameterized")).toHaveAccessibleName(
      "Include parameterized tables (1)",
    );
    expect(screen.queryByText(/hidden/)).toBeNull();
  });

  it("draws them when the box is checked, and keeps the choice in the browser", async () => {
    const { unmount } = open();
    await waitFor(() => expect(made.scenes).toHaveLength(1));
    fireEvent.click(screen.getByTestId("x-include-parameterized"));
    await waitFor(() => expect(drawnOf("table")).toEqual(["t:10", "t:11"]));
    expect(drawnOf("column")).toEqual(["c:10:email", "c:11:temp"]);
    expect(screen.getByTestId("x-include-parameterized")).toHaveAccessibleName(
      "Include parameterized tables",
    );
    unmount();

    made.scenes.length = 0;
    open();
    await waitFor(() => expect(made.scenes).toHaveLength(1));
    expect((screen.getByTestId("x-include-parameterized") as HTMLInputElement).checked).toBe(true);
    expect(drawnOf("table")).toEqual(["t:10", "t:11"]);
  });

  it("sits beside the hop control", async () => {
    open("term:1");
    await waitFor(() => expect(made.scenes).toHaveLength(1));
    const hops = screen.getByTestId("x-depth").closest(".mantine-Group-root");
    expect(hops?.nextElementSibling).toContainElement(
      screen.getByTestId("x-include-parameterized"),
    );
  });

  it("always draws a parameterized table the graph is centred on", async () => {
    open("t:11");
    await waitFor(() => expect(made.scenes).toHaveLength(1));
    expect(drawnOf("table")).toContain("t:11");
  });

  it("keeps the centre and counts what it leaves out", () => {
    const { graph, hidden } = withoutParameterized(data, new Set(["t:11"]));
    expect(graph.nodes.some((n) => n.id === "t:11")).toBe(true);
    expect(graph.nodes.some((n) => n.id === "c:11:temp")).toBe(true);
    expect(hidden).toBe(0);
    const away = withoutParameterized(data, new Set());
    expect(away.graph.nodes.some((n) => n.id === "t:11" || n.id === "c:11:temp")).toBe(false);
    expect(away.graph.edges.some((e) => [e.a, e.b].includes("c:11:temp"))).toBe(false);
    expect(away.hidden).toBe(1);
  });

  // Maintainer 2026-12-21: the choice is kept per graph surface: the ERD's is not the ontology
  // graph's, either way round.
  it("is the surface's own: the ERD and the ontology graph each keep their own", async () => {
    const lookup = {
      id: 11,
      tableName: "t11",
      domainId: "sales",
      sourceId: "src",
      columns: [{ columnName: "_nf_city", nativeFilterType: "query_param" }],
    } as unknown as ListedTable;
    const erd = () =>
      render(
        <ErdPanelAt
          tables={[lookup]}
          relationships={[]}
          domains={[]}
          checkedDomains={null}
          opens={{ table: () => true, relationships: true, entities: true }}
          onTableClick={() => undefined}
        />,
      );
    const graph = open();
    await waitFor(() => expect(made.scenes).toHaveLength(1));
    fireEvent.click(screen.getByTestId("x-include-parameterized"));
    graph.unmount();
    const first = erd();
    const box = () => screen.getByTestId("erd-include-parameterized") as HTMLInputElement;
    expect(box().checked).toBe(false);
    fireEvent.click(box());
    fireEvent.click(box());
    expect(box().checked).toBe(false);
    first.unmount();
    made.scenes.length = 0;
    open();
    await waitFor(() => expect(made.scenes).toHaveLength(1));
    expect((screen.getByTestId("x-include-parameterized") as HTMLInputElement).checked).toBe(true);
  });
});
