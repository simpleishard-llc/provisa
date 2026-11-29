// Copyright (c) 2026 Kenneth Stott
// Canary: 2b9e4c71-5d0a-4f36-8e1b-7c3a9d6f0e52
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2239: a transform is drawn on the line that applies it. The maintainer's statement on the
// starthere demo (2026-11-29) projects users.name as is and through UPPER: two lines leave
// users.name for the result's name and name_upper. The stylesheet's label nudge moved UPPER 14px up,
// off its own line onto the line into name, so the plain copy read as the UPPER one. The flow preset
// draws each label on its own line, beside the field it makes.
//
// The real cytoscape, headless (jsdom has no 2D context), with elkjs's answer held until the test
// gives it: the nodes stand where the demo drew them.

import { act } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { render } from "../../../test-utils/render";
import type { LineageGraphData } from "../../../api/lineage";

const elk = vi.hoisted(() => ({
  asked: [] as { graph: unknown; resolve: (g: unknown) => void }[],
  cores: [] as unknown[],
}));

vi.mock("elkjs/lib/elk.bundled.js", () => ({
  default: class {
    layout(graph: unknown) {
      return new Promise((resolve) => elk.asked.push({ graph, resolve }));
    }
  },
}));

vi.mock("cytoscape", async (importOriginal) => {
  type Real = ((...a: unknown[]) => unknown) & { use: (e: unknown) => void };
  const real = (await importOriginal<{ default: Real }>()).default;
  const make = (...args: unknown[]) => {
    if (typeof args[0] === "string") return real(...args);
    const o = args[0] as Record<string, unknown>;
    const cy = real({ ...o, container: undefined, headless: true, styleEnabled: true });
    elk.cores.push(cy);
    return cy;
  };
  return { default: Object.assign(make, { use: real.use.bind(real) }) };
});

import { LineageDag } from "../LineageDag";

// The statement graph the server answers (tests/unit/test_lineage_statement_transform_edge.py).
const node = (id: string, column: string, relation: string | null, kind: "source" | "derived") => ({
  id,
  column,
  relation,
  kind,
  materialized: false,
});
const GRAPH: LineageGraphData = {
  nodes: [
    node("name", "name", null, "derived"),
    node("pet_store.users.name", "name", "pet_store.users", "source"),
    node("name_upper", "name_upper", null, "derived"),
    node("inquiry_count", "inquiry_count", null, "derived"),
    node("pet_store.inquiries.id", "id", "pet_store.inquiries", "source"),
  ],
  edges: [
    {
      source: "pet_store.users.name",
      target: "name",
      transform: "users.name",
      ops: [{ name: "name", kind: "identity" }],
    },
    {
      source: "pet_store.users.name",
      target: "name_upper",
      transform: "UPPER(users.name)",
      ops: [{ name: "UPPER", kind: "sql_function" }],
    },
    {
      source: "pet_store.inquiries.id",
      target: "inquiry_count",
      transform: "COUNT(inquiries.id)",
      ops: [{ name: "COUNT", kind: "sql_function" }],
    },
  ],
  outputs: ["name", "name_upper", "inquiry_count"],
  cycles: [],
};

// Where the demo drew each field (model px, centres): users.name level with the result's name,
// name_upper and inquiry_count stacked under it.
const AT: Record<string, { x: number; y: number }> = {
  "pet_store.users.name": { x: 0, y: 0 },
  "pet_store.inquiries.id": { x: 0, y: 90 },
  name: { x: 220, y: -26 },
  name_upper: { x: 220, y: 4 },
  inquiry_count: { x: 220, y: 34 },
};

interface ElkGraph {
  id: string;
  x?: number;
  y?: number;
  width?: number;
  height?: number;
  children?: ElkGraph[];
}
/** ELK's answer: every field where AT puts it (ELK gives top-left corners, relative to the
 * parent); a group round its fields. */
function placed(graph: ElkGraph, origin = { x: 0, y: 0 }): ElkGraph {
  const kids = graph.children ?? [];
  if (kids.length === 0) {
    const c = AT[graph.id] ?? { x: 0, y: 0 };
    const w = graph.width ?? 0;
    const h = graph.height ?? 0;
    return { ...graph, x: c.x - w / 2 - origin.x, y: c.y - h / 2 - origin.y };
  }
  if (graph.id === "root") return { ...graph, x: 0, y: 0, children: kids.map((k) => placed(k)) };
  // A group: its box round its fields, the fields relative to it.
  const corners = kids.map((k) => {
    const c = AT[k.id] ?? { x: 0, y: 0 };
    return { x: c.x - (k.width ?? 0) / 2, y: c.y - (k.height ?? 0) / 2 };
  });
  const at = {
    x: Math.min(...corners.map((c) => c.x)) - 10,
    y: Math.min(...corners.map((c) => c.y)) - 30,
  };
  return { ...graph, ...at, children: kids.map((k) => placed(k, at)) };
}

type Pt = { x: number; y: number };
interface End {
  id(): string;
  position(): Pt;
  width(): number;
  height(): number;
}
interface Edge {
  id(): string;
  data(k: string): unknown;
  style(k: string): unknown;
  source(): End;
  target(): End;
}
interface Core {
  edges(): { map<T>(fn: (e: Edge) => T): T[] };
}

const px = (v: unknown) => parseFloat(String(v ?? 0));

/** The line an edge is drawn on: straight (one per pair of fields), along the line between the two
 * fields' centres, from where it leaves the source's box to where it meets the target's. */
function lineOf(e: Edge): { s: Pt; t: Pt } {
  const leave = (from: End, to: End): Pt => {
    const a = from.position();
    const b = to.position();
    const dx = b.x - a.x;
    const dy = b.y - a.y;
    const k = Math.min(
      dx === 0 ? Infinity : from.width() / 2 / Math.abs(dx),
      dy === 0 ? Infinity : from.height() / 2 / Math.abs(dy),
    );
    return { x: a.x + k * dx, y: a.y + k * dy };
  };
  return { s: leave(e.source(), e.target()), t: leave(e.target(), e.source()) };
}

/** Where an edge's transform is drawn: cytoscape centres a straight line's label on its middle,
 * and its margins move it from there. */
function labelAt(e: Edge): { text: string; at: Pt } {
  const { s, t } = lineOf(e);
  return {
    text: String(e.style("label") ?? ""),
    at: {
      x: (s.x + t.x) / 2 + px(e.style("text-margin-x")),
      y: (s.y + t.y) / 2 + px(e.style("text-margin-y")),
    },
  };
}

/** How far ``p`` stands from the segment ``a``-``b``. */
function distance(p: Pt, a: Pt, b: Pt): number {
  const dx = b.x - a.x;
  const dy = b.y - a.y;
  const k = Math.max(0, Math.min(1, ((p.x - a.x) * dx + (p.y - a.y) * dy) / (dx * dx + dy * dy)));
  return Math.hypot(p.x - (a.x + k * dx), p.y - (a.y + k * dy));
}

async function drawn(): Promise<Edge[]> {
  render(<LineageDag graph={GRAPH} />);
  await act(async () => {
    await vi.waitFor(() => expect(elk.asked).toHaveLength(1));
  });
  await act(async () => elk.asked[0].resolve(placed(elk.asked[0].graph as ElkGraph)));
  const core = elk.cores[elk.cores.length - 1] as Core;
  return core.edges().map((e) => e);
}

beforeEach(() => {
  elk.asked = [];
  elk.cores = [];
  vi.stubGlobal(
    "ResizeObserver",
    class {
      observe() {}
      disconnect() {}
    },
  );
});
afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("the Lineage page draws each transform on its own line", () => {
  it("UPPER on users.name -> name_upper, the plain copy users.name -> name unlabelled", async () => {
    const edges = await drawn();
    const into = (target: string) => {
      const e = edges.find((x) => x.target().id() === target);
      if (!e) throw new Error(`no line into ${target}`);
      return e;
    };
    expect(labelAt(into("name")).text).toBe("");
    const upper = labelAt(into("name_upper"));
    expect(upper.text).toBe("UPPER");
    expect(labelAt(into("inquiry_count")).text).toBe("COUNT");

    // UPPER is drawn on the line into name_upper, and nearer it than the line into name.
    const own = lineOf(into("name_upper"));
    const other = lineOf(into("name"));
    expect(distance(upper.at, own.s, own.t)).toBeLessThan(1);
    expect(distance(upper.at, own.s, own.t)).toBeLessThan(distance(upper.at, other.s, other.t));
  });
});
