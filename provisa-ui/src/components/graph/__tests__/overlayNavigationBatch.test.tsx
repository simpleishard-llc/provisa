// Copyright (c) 2026 Kenneth Stott
// Canary: 500a168f-aa2f-40a3-adb4-e7826eb497a8
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2135: Show children and Show parents of several nodes ask one query per label, not one per
// node, and keep each node's own neighbours apart. REQ-1949: neighbours a row limit cut are asked for
// again in halves, and those of one node are said to be cut.

import { afterEach, describe, expect, it, vi } from "vitest";
import { useState } from "react";
import { act, render, renderHook, screen } from "../../../test-utils/render";
import { GraphCutNote } from "../GraphCanvas";
import type { GNode } from "../graph-model";
import { useOverlayNavigation, type OverlayMap } from "../frame/use-overlay-navigation";

const node = (label: string, id: number): GNode => ({
  id,
  label,
  tableLabel: label,
  properties: {},
});
const rel = (type: string, source: string, target: string) => ({
  type,
  source,
  target,
  properties: [],
  join: type,
  constantSource: false,
});
const CUT = { code: "statement.rows_cut", params: { limit: 2, kind: "role" }, message: "cut" };

/** Each node has one neighbour, numbered 100 past it; an answer about more than ``most`` nodes, or
 * about a node of ``cutAlone``, is cut to ``most`` rows. */
function serve({ most = Infinity, cutAlone = [] as number[] } = {}) {
  const asked: string[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (_url: string, init: RequestInit) => {
      const { query } = JSON.parse(init.body as string) as { query: string };
      asked.push(query);
      const label = /\(n:(\w+)\)/.exec(query)![1];
      const ids = /IN \[([^\]]*)\]/.exec(query)![1].split(", ").map(Number);
      const other = query.includes("(child:") ? "child" : "parent";
      const rows = ids.slice(0, most).map((id) => {
        const n = node(label, id);
        const far = node("Item", id + 100);
        const [startNode, endNode] = other === "child" ? [n, far] : [far, n];
        const r = {
          identity: `${label}${id}`,
          type: "HAS",
          start: startNode.id,
          end: endNode.id,
          properties: {},
          startNode,
          endNode,
        };
        return { n, r, [other]: far };
      });
      const cut = ids.length > most || ids.some((id) => cutAlone.includes(id));
      return new Response(JSON.stringify({ rows }), {
        headers: cut ? { "X-Provisa-Warnings": JSON.stringify([CUT]) } : {},
      });
    }),
  );
  return asked;
}

const NODES = [1, 2, 3, 4].map((id) => node("Order", id)).concat(node("Customer", 1));
const keyOf = (n: GNode) => `${n.label}:${n.id}`;
const KEYS = NODES.map(keyOf);
const FRAME_NODES = new Map(NODES.map((n) => [keyOf(n), n]));
const RELS = ["Order", "Customer"].flatMap((l) => [rel("HAS", l, "Item"), rel("IN", "Item", l)]);
const SCOPE = {
  nodeLabels: ["Order", "Customer", "Item"].map((tableLabel) => ({
    domainLabel: null,
    domainId: "sales",
    tableLabel,
    systemDomain: false,
  })),
  checkedDomains: new Set<string>(),
};

const navigation = () =>
  renderHook(() => {
    const [overlayData, setOverlayData] = useState<OverlayMap>(new Map());
    const handlers = useOverlayNavigation({
      overlayData,
      setOverlayData,
      frameNodes: FRAME_NODES,
      schemaRels: RELS,
      parameterized: new Set(),
      pathScope: SCOPE,
    });
    return { overlayData, ...handlers };
  }).result;

afterEach(() => vi.unstubAllGlobals());

describe("the neighbours of several nodes", () => {
  it.each([
    ["children", false],
    ["children", true],
    ["parents", false],
    ["parents", true],
  ] as const)("asks one query per label for %s (circular: %s)", async (way, circular) => {
    const asked = serve();
    const nav = navigation();
    const toggle = () =>
      way === "children"
        ? nav.current.handleToggleChildrenBatch(KEYS, circular)
        : nav.current.handleToggleParentsBatch(KEYS, circular);
    await act(toggle);
    expect(asked).toHaveLength(2);
    expect(asked[0]).toContain("WHERE id(n) IN [1, 2, 3, 4]");
    expect(asked[1]).toContain("(n:Customer)");
    const suffix = circular ? `:${way}:circular` : `:${way}`;
    expect([...nav.current.overlayData.keys()]).toEqual(KEYS.map((k) => `${k}${suffix}`));
    // Each node holds its own neighbour alone.
    expect([...nav.current.overlayData.get(`Order:3${suffix}`)!.nodes.keys()].sort()).toEqual([
      "Item:103",
      "Order:3",
    ]);
    await act(toggle);
    expect(nav.current.overlayData.size).toBe(0);
    expect(asked).toHaveLength(2);
  });

  it("asks only for the nodes not showing theirs yet", async () => {
    const asked = serve();
    const nav = navigation();
    await act(() => nav.current.handleToggleChildren("Order:2"));
    await act(() => nav.current.handleToggleChildrenBatch(["Order:1", "Order:2", "Order:3"]));
    expect(asked[1]).toContain("IN [1, 3]");
    expect(nav.current.overlayData.size).toBe(3);
  });

  it("asks again in halves where a row limit cut the answer, and loses no node's", async () => {
    const asked = serve({ most: 2 });
    const nav = navigation();
    await act(() => nav.current.handleToggleChildrenBatch(KEYS.slice(0, 4)));
    expect(asked.map((q) => /IN (\[.*?\])/.exec(q)![1])).toEqual([
      "[1, 2, 3, 4]",
      "[1, 2]",
      "[3, 4]",
    ]);
    expect(nav.current.overlayData.size).toBe(4);
    expect([...nav.current.overlayData.values()].some((o) => o.cut)).toBe(false);
  });

  it("keeps the warning on the one node whose own neighbours are cut", async () => {
    serve({ cutAlone: [3] });
    const nav = navigation();
    await act(() => nav.current.handleToggleChildrenBatch(KEYS.slice(0, 4)));
    expect(nav.current.overlayData.size).toBe(4);
    expect([...nav.current.overlayData].filter(([, o]) => o.cut).map(([k]) => k)).toEqual([
      "Order:3:children",
    ]);
  });

  it("says over the drawing that they were cut, and nothing where all are drawn", () => {
    const { rerender } = render(<GraphCutNote count={null} cut={CUT} />);
    expect(screen.getByTestId("graph-neighbours-cut")).toHaveTextContent("cut at 2 rows");
    rerender(<GraphCutNote count={null} />);
    expect(screen.queryByTestId("graph-cut-note")).toBeNull();
  });
});
