// Copyright (c) 2026 Kenneth Stott
// Canary: 6f2d8a41-3c97-4b0e-a5d2-9e1b7c4f0a63
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2176 (maintainer 2026-12-22): a write to the graph session that RETURNs answers as a read
// does -- rows keyed by the returned names, the drawn columns named (graph_columns) -- so its frame
// draws the session's nodes and relationships and tables them, exactly as a read's.

import { describe, it, expect, vi } from "vitest";
import { fireEvent, render, screen, within } from "../../../test-utils/render";
import { GraphFrame } from "../GraphFrame";
import { frameStatement, showing, type CypherAnswer } from "../frameStatements";
import type { FrameData } from "../graph-model";

// The canvas draws into a 2D context jsdom does not have: what the frame hands it is asked of.
const canvas = vi.hoisted(() => ({ props: {} as Record<string, unknown> }));
vi.mock("../GraphCanvas", () => ({
  GraphCanvas: (props: Record<string, unknown>) => {
    canvas.props = props;
    return null;
  },
  GraphCutNote: () => null,
}));

const CREATE =
  "CREATE (a:Gizmo {name: 'g'}), (b:Wobble {name: 'w'}), (c:Sprocket {name: 's'}), " +
  "(a)-[r:FLONKS_TO]->(b), (b)-[q:ORBITS]->(c) RETURN ";

function node(id: string, label: string, name: string) {
  return { id, label, tableLabel: label, properties: { name }, labels: [label] };
}

const G = node("e:1", "Gizmo", "g");
const W = node("e:2", "Wobble", "w");
const S = node("e:3", "Sprocket", "s");

function rel(identity: string, type: string, from: typeof G, to: typeof G) {
  return {
    identity,
    start: from.id,
    end: to.id,
    type,
    properties: {},
    startNode: from,
    endNode: to,
  };
}

/** The /data/cypher answer of the write, as the server answers it (test_cypher_page_session). */
function answer(returned: string, body: CypherAnswer["body"]): CypherAnswer {
  return { statement: CREATE + returned, status: 200, body };
}

const NODES = answer("a, b, c", {
  columns: ["a", "b", "c"],
  rows: [{ a: G, b: W, c: S }],
  graph_columns: { a: "node", b: "node", c: "node" },
});

const RELS = answer("r, q", {
  columns: ["r", "q"],
  rows: [{ r: rel("r:4", "FLONKS_TO", G, W), q: rel("r:5", "ORBITS", W, S) }],
  graph_columns: { r: "node", q: "node" },
});

function frameOf(a: CypherAnswer): FrameData {
  return { id: "f1", query: a.statement, ...showing(frameStatement(a, 300, {})) } as FrameData;
}

function show(f: FrameData) {
  return render(
    <GraphFrame
      frame={f}
      language="cypher"
      onClose={() => {}}
      onRerun={() => {}}
      schemaRels={[]}
      parameterized={new Set()}
      pathScope={{ nodeLabels: [], checkedDomains: new Set() }}
      colorOverrides={{}}
      sizeOverrides={{}}
      labelProperty={{}}
      sizeByProperty={{}}
      sizeMultiplier={{}}
      relLineOverrides={{}}
      onColorChange={() => {}}
      pkMap={{}}
      labelToTableLabel={{}}
      labelToTableId={{}}
    />,
  );
}

describe("a graph-session write's RETURN", () => {
  it("of three nodes has a graph view drawing the three", () => {
    canvas.props = {};
    show(frameOf(NODES));
    expect(screen.getByTestId("graph-frame-view-graph-btn")).toBeTruthy();
    const drawn = canvas.props.nodes as Map<string, unknown>;
    expect([...drawn.keys()].sort()).toEqual(["Gizmo:e:1", "Sprocket:e:3", "Wobble:e:2"]);
  });

  it("of its two relationships draws two edges between the three nodes", () => {
    canvas.props = {};
    show(frameOf(RELS));
    expect((canvas.props.edges as Map<string, unknown>).size).toBe(2);
    expect((canvas.props.nodes as Map<string, unknown>).size).toBe(3);
  });

  it("has a table view of one row with a column per returned name", () => {
    show(frameOf(NODES));
    fireEvent.click(screen.getByTestId("graph-frame-view-table-btn"));
    const table = screen.getByTestId("table-view-table");
    const headers = within(table)
      .getAllByRole("columnheader")
      .map((th) => th.textContent)
      .filter(Boolean);
    expect(headers).toEqual(["a", "b", "c"]);
    const rows = within(table).getAllByRole("row");
    expect(rows).toHaveLength(2); // the header and one row
    const cells = within(rows[1])
      .getAllByRole("cell")
      .slice(1)
      .map((td) => JSON.parse(td.textContent ?? "") as { label: string });
    expect(cells.map((n) => n.label)).toEqual(["Gizmo", "Wobble", "Sprocket"]);
  });
});
