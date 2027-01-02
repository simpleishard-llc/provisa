// Copyright (c) 2026 SimpleIsHard LLC
// Canary: 5ed98860-a565-4a28-9421-1620893b54c6
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2174 (amended 2026-12-17, VIEWS IN GRAPHS): beside Include parameterized tables, the context
// graphs have an Include views checkbox, off by default. Off, a term's groundings are drawn
// through base tables only: a view (a __derived__ table) is drawn only where one of its columns
// computes its own value, which the server's column lineage tells (passes_through), never the
// view's SQL. On, views are drawn as before, and each view node offers the Lineage action.
// (Amended 2026-12-24, AN OPTION WITH NOTHING TO SHOW IS NOT DRAWN:) each of the two options is
// drawn only when the graph, at its centre and hops, has one of its kind, its box on or off.

import { beforeEach, describe, expect, it, vi } from "vitest";
import { act, fireEvent, render, screen, waitFor } from "../../../test-utils/render";
import type { GraphData } from "../graphModel";

type Calls = Record<string, ReturnType<typeof vi.fn>>;
const made = vi.hoisted(() => ({
  scenes: [] as Calls[],
  callbacks: [] as { onSelect: (h: { kind: string; id: string }) => void }[],
}));
vi.mock("../graphScene", () => ({
  GraphScene: class {
    constructor(
      _canvas: unknown,
      _labels: unknown,
      callbacks: { onSelect: (h: { kind: string; id: string }) => void },
    ) {
      made.callbacks.push(callbacks);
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

import { GraphExplorer } from "../GraphExplorer";
import { ONTOLOGY_SCOPE, withoutViews } from "../graphModel";
import { glossaryGraph, type TermRow } from "../ontologyData";
import { DERIVED_SOURCE_ID } from "../../../types/admin";

// Table 10 is a base table; view 20 passes 10's email through; view 21 computes its margin.
const ref = (table: number, column: string, view?: { passesThrough: boolean }) => ({
  columnKey: `${table}:${column}`,
  columnName: column,
  tableId: table,
  tableName: `t${table}`,
  domainId: "sales",
  column: view ? { passesThrough: view.passesThrough } : { passesThrough: null },
  registeredTable: {
    id: table,
    sourceId: view ? DERIVED_SOURCE_ID : "erp",
    passesThrough: view ? view.passesThrough : null,
  },
});
/** A column of table 30, which is read with a parameter (REQ-1986). */
const parameterRef = () => {
  const r = ref(30, "temp");
  const tableColumns = [{ columnKey: "30:_nf_city", parameterOpaque: true }];
  return { ...r, registeredTable: { ...r.registeredTable, tableColumns } };
};
const term = (id: number, name: string, refs: TermRow["refs"]): TermRow => ({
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
  [
    term(1, "Customer", [ref(10, "email"), ref(20, "email", { passesThrough: true })]),
    term(2, "Margin", [ref(21, "margin", { passesThrough: false })]),
  ],
  [{ id: 1, fromTermId: 2, toTermId: 1, relType: "RELATED_TO" }],
);

const lastDrawn = () => made.scenes[0].setData.mock.lastCall?.[0] as GraphData;
const drawnOf = (type: string) =>
  lastDrawn()
    .nodes.filter((n) => n.type === type)
    .map((n) => n.id)
    .sort();

function open(
  focus: string | null = null,
  { of = data, ...props }: { of?: GraphData } & Partial<Parameters<typeof GraphExplorer>[0]> = {},
) {
  return render(
    <GraphExplorer
      data={of}
      scope={ONTOLOGY_SCOPE}
      preset="ontology"
      focus={focus}
      depth={2}
      settingsKey={{ kind: "ontology", subject: null }}
      exportName="ontology"
      testId="x"
      {...props}
    />,
  );
}

beforeEach(() => {
  made.scenes.length = 0;
  made.callbacks.length = 0;
});

describe("REQ-2174: graphs and views", () => {
  it("marks a __derived__ table as a view, named as SQL reads it, and a pass-through column", () => {
    expect(data.nodes.find((n) => n.id === "t:20")?.view).toBe('"sales"."t20"');
    expect(data.nodes.find((n) => n.id === "t:21")?.view).toBe('"sales"."t21"');
    expect(data.nodes.find((n) => n.id === "t:10")?.view).toBeUndefined();
    expect(data.nodes.find((n) => n.id === "c:20:email")?.passesThrough).toBe(true);
    expect(data.nodes.find((n) => n.id === "c:21:margin")?.passesThrough).toBeUndefined();
  });

  it("leaves pass-through views out by default and keeps a view that computes", async () => {
    open();
    await waitFor(() => expect(made.scenes).toHaveLength(1));
    expect(drawnOf("table")).toEqual(["t:10", "t:21"]);
    expect(drawnOf("column")).toEqual(["c:10:email", "c:21:margin"]);
    expect((screen.getByTestId("x-include-views") as HTMLInputElement).checked).toBe(false);
    expect(screen.getByTestId("x-include-views")).toHaveAccessibleName("Include views (1)");
    expect(screen.queryByText(/hidden/)).toBeNull();
  });

  it("draws every view when the box is checked, and keeps the choice in the browser", async () => {
    const { unmount } = open();
    await waitFor(() => expect(made.scenes).toHaveLength(1));
    fireEvent.click(screen.getByTestId("x-include-views"));
    await waitFor(() => expect(drawnOf("table")).toEqual(["t:10", "t:20", "t:21"]));
    expect(drawnOf("column")).toEqual(["c:10:email", "c:20:email", "c:21:margin"]);
    expect(screen.getByTestId("x-include-views")).toHaveAccessibleName("Include views");
    unmount();

    made.scenes.length = 0;
    open();
    await waitFor(() => expect(made.scenes).toHaveLength(1));
    expect((screen.getByTestId("x-include-views") as HTMLInputElement).checked).toBe(true);
    expect(drawnOf("table")).toEqual(["t:10", "t:20", "t:21"]);
  });

  it("sits beside Include parameterized tables", async () => {
    open("term:1", {
      of: glossaryGraph(
        [term(1, "Customer", [ref(20, "email", { passesThrough: true }), parameterRef()])],
        [],
      ),
    });
    await waitFor(() => expect(made.scenes).toHaveLength(1));
    const params = screen.getByTestId("x-include-parameterized").closest(".mantine-Group-root");
    expect(params?.nextElementSibling).toContainElement(screen.getByTestId("x-include-views"));
  });

  it("keeps the centre and counts what it leaves out", () => {
    const kept = withoutViews(data, new Set(["t:20"]));
    expect(kept.graph.nodes.some((n) => n.id === "c:20:email")).toBe(true);
    expect(kept.hidden).toBe(0);
    const away = withoutViews(data, new Set());
    expect(away.graph.nodes.some((n) => n.id === "t:20" || n.id === "c:20:email")).toBe(false);
    expect(away.graph.edges.some((e) => [e.a, e.b].includes("c:20:email"))).toBe(false);
    expect(away.graph.nodes.some((n) => n.id === "t:21")).toBe(true);
    expect(away.hidden).toBe(1);
  });

  it("offers a view's Lineage action, opening the lineage of SELECT * FROM the view", async () => {
    open();
    await waitFor(() => expect(made.scenes).toHaveLength(1));
    fireEvent.click(screen.getByTestId("x-include-views"));
    await waitFor(() => expect(drawnOf("table")).toContain("t:20"));
    act(() => made.callbacks.at(-1)?.onSelect({ kind: "node", id: "t:20" }));
    const link = await screen.findByTestId("x-lineage");
    expect(link.getAttribute("href")).toBe(
      `/lineage?sql=${encodeURIComponent('SELECT * FROM "sales"."t20"')}`,
    );
    // A base table is no view: it has no Lineage action.
    act(() => made.callbacks.at(-1)?.onSelect({ kind: "node", id: "t:10" }));
    await waitFor(() => expect(screen.queryByTestId("x-lineage")).toBeNull());
  });
});

describe("REQ-2174: an Include option with nothing to show is not drawn", () => {
  const plain = glossaryGraph([term(1, "Inquiry", [ref(10, "email")])], []);
  const box = (what: string) => screen.queryByTestId(`x-include-${what}`);

  it.each([
    ["in the full toolbar", false],
    ["inline", true],
  ])(
    "draws neither for a graph with no view and no parameterized table, %s",
    async (_, snippet) => {
      open("term:1", { of: plain, snippet });
      await waitFor(() => expect(made.scenes).toHaveLength(1));
      expect(screen.getByTestId("x-depth")).toBeInTheDocument();
      expect(box("views")).toBeNull();
      expect(box("parameterized")).toBeNull();
    },
  );

  it("draws each for its own kind alone, its box on or off", async () => {
    const { unmount } = open();
    await waitFor(() => expect(made.scenes).toHaveLength(1));
    expect(box("parameterized")).toBeNull();
    fireEvent.click(box("views") as HTMLElement);
    await waitFor(() => expect(drawnOf("table")).toContain("t:20"));
    expect(box("views")).toBeChecked();
    unmount();

    made.scenes.length = 0;
    open(null, { of: glossaryGraph([term(1, "Weather", [parameterRef()])], []) });
    await waitFor(() => expect(made.scenes).toHaveLength(1));
    expect(box("views")).toBeNull();
    fireEvent.click(box("parameterized") as HTMLElement);
    await waitFor(() => expect(drawnOf("table")).toEqual(["t:30"]));
    expect(box("parameterized")).toBeChecked();
  });

  it("counts a view the graph always draws, one that computes its value", async () => {
    open(null, {
      of: glossaryGraph([term(2, "Margin", [ref(21, "margin", { passesThrough: false })])], []),
    });
    await waitFor(() => expect(made.scenes).toHaveLength(1));
    expect(drawnOf("table")).toEqual(["t:21"]);
    expect(box("views")).not.toBeNull();
  });

  it("counts what the hops reach: a view further out brings the option with it", async () => {
    // Inquiry - Customer - Order, the view two steps from the centre.
    const chain = glossaryGraph(
      [
        term(1, "Inquiry", [ref(10, "email")]),
        term(2, "Customer", [ref(11, "name")]),
        term(3, "Order", [ref(20, "email", { passesThrough: true })]),
      ],
      [
        { id: 1, fromTermId: 1, toTermId: 2, relType: "RELATED_TO" },
        { id: 2, fromTermId: 2, toTermId: 3, relType: "RELATED_TO" },
      ],
    );
    open("term:1", { of: chain, depth: 1 });
    await waitFor(() => expect(made.scenes).toHaveLength(1));
    expect(box("views")).toBeNull();
    fireEvent.click(screen.getByRole("radio", { name: "2" }));
    await waitFor(() => expect(box("views")).not.toBeNull());
    fireEvent.click(screen.getByRole("radio", { name: "1" }));
    await waitFor(() => expect(box("views")).toBeNull());
  });

  it("keeps the choice while the option is not drawn, and applies it again", async () => {
    const first = open();
    await waitFor(() => expect(made.scenes).toHaveLength(1));
    fireEvent.click(box("views") as HTMLElement);
    first.unmount();

    made.scenes.length = 0;
    const second = open(null, { of: plain });
    await waitFor(() => expect(made.scenes).toHaveLength(1));
    expect(box("views")).toBeNull();
    second.unmount();

    made.scenes.length = 0;
    open();
    await waitFor(() => expect(made.scenes).toHaveLength(1));
    expect(box("views")).toBeChecked();
    expect(drawnOf("table")).toContain("t:20");
  });
});
