// Copyright (c) 2026 Kenneth Stott
// Canary: 36b7656a-421a-4269-9874-7a18afaee5af
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-644: a frame's nodes carry the number of the connected component each is in, so a graph in several
// disconnected parts is grouped, and outlined, one part at a time.

import { renderHook } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { buildClusterElements } from "../graph-clusters";
import { componentNumbers } from "../graph-components";
import { graphBody } from "../graph-export";
import type { FrameData, GEdge, GNode } from "../graph-model";
import { groupOptions } from "../frame/frame-meta";
import { useFrameDerivedData } from "../frame/use-frame-derived-data";

const node = (label: string, id: number): GNode => ({
  id,
  label,
  tableLabel: label,
  properties: {},
});
const key = (n: GNode) => `${n.label}:${n.id}`;
const edge = (from: GNode, to: GNode): GEdge => ({
  identity: `${key(from)}>${key(to)}`,
  start: from.id,
  end: to.id,
  type: "KNOWS",
  startNode: from,
  endNode: to,
  properties: {},
});
const nodesOf = (...list: GNode[]) => new Map(list.map((n) => [key(n), n]));
const edgesOf = (...list: GEdge[]) => new Map(list.map((e) => [e.identity, e]));
const numbers = (nodes: Map<string, GNode>, edges: Map<string, GEdge>) =>
  Object.fromEntries(componentNumbers(nodes, edges));

const [a, b, c, d, e, f] = [1, 2, 3, 4, 5, 6].map((id) => node("P", id));

describe("a graph's connected components", () => {
  it("are numbered from the largest, whatever order the nodes came in", () => {
    const nodes = nodesOf(a, b, c, d, e, f);
    // f alone; a and b; c, d and e, joined by relationships that point apart.
    expect(numbers(nodes, edgesOf(edge(a, b), edge(d, c), edge(d, e)))).toEqual({
      "P:3": 1,
      "P:4": 1,
      "P:5": 1,
      "P:1": 2,
      "P:2": 2,
      "P:6": 3,
    });
  });

  it("of one size are numbered in the order their first nodes came", () => {
    expect(numbers(nodesOf(c, a, b, d), edgesOf(edge(a, b), edge(d, c)))).toEqual({
      "P:3": 1,
      "P:4": 1,
      "P:1": 2,
      "P:2": 2,
    });
  });

  it("keeps two labels' nodes of one id apart", () => {
    const [pet, vet] = [node("Pet", 1), node("Vet", 1)];
    expect(numbers(nodesOf(pet, vet), new Map())).toEqual({ "Pet:1": 1, "Vet:1": 2 });
  });

  it("is one through a node that is not numbered itself, and holds a cycle and a self relation", () => {
    const cycle = edgesOf(edge(a, b), edge(b, c), edge(c, a), edge(a, a));
    expect(new Set(componentNumbers(nodesOf(a, c), cycle).values())).toEqual(new Set([1]));
    expect(numbers(nodesOf(a, c), edgesOf(edge(a, b), edge(c, b)))).toEqual({ "P:1": 1, "P:3": 1 });
    expect(numbers(new Map(), new Map())).toEqual({});
  });
});

const frame = (nodes: Map<string, GNode>, edges: Map<string, GEdge>): FrameData => ({
  id: "f",
  query: "q",
  status: "done",
  nodes,
  edges,
  rows: [],
  columns: [],
});
const derived = (over: FrameData, overlay: Parameters<typeof useFrameDerivedData>[1] = new Map()) =>
  renderHook(() => useFrameDerivedData(over, overlay)).result.current.augmentedNodes;
const offered = (nodes: Map<string, GNode>) => groupOptions(nodes).map((o) => o.value);

describe("a frame grouped by component", () => {
  const split = derived(frame(nodesOf(a, b, c, d, e), edgesOf(edge(a, b), edge(c, d))));

  it("is offered, once, when the graph is in more than one part", () => {
    expect(offered(split).filter((v) => v === "componentNo")).toHaveLength(1);
    expect(offered(derived(frame(nodesOf(a, b), edgesOf(edge(a, b)))))).not.toContain(
      "componentNo",
    );
  });

  it("outlines each part with its own nodes", () => {
    const els = buildClusterElements(split, new Map(), "componentNo");
    expect(els.filter((x) => x.data._cluster).map((x) => x.data.label)).toEqual(["1", "2", "3"]);
    const inHull = (n: GNode) => els.find((x) => x.data.id === key(n))!.data.parent;
    expect(inHull(a)).toBe(inHull(b));
    expect(inHull(c)).toBe(inHull(d));
    expect(new Set([inHull(a), inHull(c), inHull(e)]).size).toBe(3);
  });

  it("is one part again once a followed relationship joins them", () => {
    const joined = edgesOf(edge(b, c));
    const overlay = new Map([["P:2:children", { nodes: new Map<string, GNode>(), edges: joined }]]);
    const nodes = derived(frame(nodesOf(a, b, c, d), edgesOf(edge(a, b), edge(c, d))), overlay);
    expect([...nodes.values()].map((n) => n.properties.componentNo)).toEqual([1, 1, 1, 1]);
  });

  it("is a number of the drawing, never exported as the node's own", () => {
    expect(graphBody([...split.values()], []).nodes.map((n) => n.properties)).toEqual(
      [...split.values()].map(() => ({})),
    );
  });
});
