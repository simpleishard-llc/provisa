// Copyright (c) 2026 Kenneth Stott
// Canary: 5d2b8e71-4c9a-4f36-b0e8-93a1c7d4f62e
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2116 (maintainer 2026-12-07): a native box is titled by its source and the native thing it
// reads, so two tables of one source are two boxes told apart by name; a long title is cut with an
// ellipsis and the hover card names it whole.
//
// The real cytoscape, headless (jsdom has no 2D context), with elkjs's answer held until the test
// gives it.

import { act } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen } from "../../../test-utils/render";

const elk = vi.hoisted(() => ({
  /** The graphs ELK was asked to lay out, each with its answer. */
  asked: [] as {
    graph: unknown;
    resolve: (g: unknown) => void;
    reject: (e: unknown) => void;
  }[],
  /** The cores made, in order. */
  cores: [] as unknown[],
}));

vi.mock("elkjs/lib/elk.bundled.js", () => ({
  default: class {
    layout(graph: unknown) {
      return new Promise((resolve, reject) => elk.asked.push({ graph, resolve, reject }));
    }
  },
}));

vi.mock("cytoscape", async (importOriginal) => {
  type Real = ((...a: unknown[]) => unknown) & { use: (e: unknown) => void };
  const real = (await importOriginal<{ default: Real }>()).default;
  const make = (...args: unknown[]) => {
    // cytoscape("layout", name): an extension's registration.
    if (typeof args[0] === "string") return real(...args);
    const o = args[0] as Record<string, unknown>;
    const cy = real({ ...o, container: undefined, headless: true, styleEnabled: true });
    elk.cores.push(cy);
    return cy;
  };
  return { default: Object.assign(make, { use: real.use.bind(real) }) };
});

import { LineageDag } from "../LineageDag";

interface ElkGraph {
  id: string;
  x?: number;
  y?: number;
  children?: ElkGraph[];
}

/** ELK has been asked: the layout has started. */
const started = () =>
  act(async () => {
    await vi.waitFor(() => expect(elk.asked).toHaveLength(1));
  });

/** ELK's answer: every node at a place of its own, 200 apart. */
const placed = (graph: ElkGraph): ElkGraph => ({
  ...graph,
  x: graph.x ?? 0,
  y: graph.y ?? 0,
  children: graph.children?.map((c, i) => ({ ...placed(c), x: i * 200, y: i * 200 })),
});
const answer = () => act(async () => elk.asked[0].resolve(placed(elk.asked[0].graph as ElkGraph)));

const native = (table: string, title: string) => ({
  relation: `pet_store.${table}`,
  source: "inquiries-sqlite",
  title,
  type: "sqlite",
  hints: {},
  address: [{ what: "table", value: `default.${table}` }],
  served: { mode: "virtual" },
});

const LONG = "inquiries-sqlite · GET /v2/customers/{customerId}/orders/{orderId}/line-items";

const GRAPH = {
  nodes: ["users", "inquiries"].flatMap((t) => [
    {
      id: `native:pet_store.${t}.id`,
      column: "id",
      relation: `native:pet_store.${t}`,
      kind: "native",
      materialized: false,
    },
    {
      id: `pet_store.${t}.id`,
      column: "id",
      relation: `pet_store.${t}`,
      kind: "source",
      materialized: false,
    },
  ]),
  edges: ["users", "inquiries"].map((t) => ({
    source: `native:pet_store.${t}.id`,
    target: `pet_store.${t}.id`,
    transform: "id",
    ops: [],
  })),
  outputs: [],
  cycles: [],
  natives: {
    "native:pet_store.users": native("users", "inquiries-sqlite · users"),
    "native:pet_store.inquiries": native("inquiries", LONG),
  },
} as never;

interface TitledCore {
  getElementById(id: string): {
    data(k: string): unknown;
    emit(event: string | { type: string; renderedPosition: { x: number; y: number } }): void;
  };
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

describe("a native box's title", () => {
  it("names the source and the table it reads", async () => {
    render(<LineageDag graph={GRAPH} />);
    await started();
    await answer();
    const core = elk.cores[elk.cores.length - 1] as TitledCore;
    expect(core.getElementById("rel:native:pet_store.users").data("title")).toBe(
      "SQLITE · INQUIRIES-SQLITE · USERS",
    );
  });

  it("is cut with an ellipsis when long, and named whole on hover", async () => {
    render(<LineageDag graph={GRAPH} />);
    await started();
    await answer();
    const core = elk.cores[elk.cores.length - 1] as TitledCore;
    const box = core.getElementById("rel:native:pet_store.inquiries");
    const title = box.data("title") as string;
    expect(title.startsWith("SQLITE · INQUIRIES-SQLITE · GET")).toBe(true);
    expect(title.endsWith("…")).toBe(true);
    // A group's card sits at the pointer: the event carries where it is.
    act(() => box.emit({ type: "mouseover", renderedPosition: { x: 10, y: 10 } }));
    expect(await screen.findByText(`SQLite · ${LONG}`)).toBeInTheDocument();
  });
});
