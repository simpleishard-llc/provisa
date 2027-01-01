// Copyright (c) 2026 Kenneth Stott
// Canary: 8d3c51f7-0e92-4b6a-b1f4-7a25c90e6d13
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2459, REQ-1921: an ERD that opens on a withdrawn table or relationship draws it, Show
// withdrawn left off; and the pointer is shown over what a click opens (useErdOpens), and over
// nothing else. ErdView and ErdPanel are real, drawn by the real cytoscape; the reads are stood in for.

import { act, fireEvent, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { render } from "../../../test-utils/render";
import { graphStylesheet } from "../../provisa-graph/stylesheet";
import { graphTokens } from "../../provisa-graph/tokens";

type Ele = { length: number; emit(event: unknown): void };
const drawn = vi.hoisted(() => ({
  cy: null as null | { getElementById(id: string): Ele; container(): HTMLElement },
}));
vi.mock("cytoscape", async (importOriginal) => {
  const real = (await importOriginal<{ default: (o: unknown) => unknown }>()).default;
  const keeping = Object.assign((...args: unknown[]) => {
    const made = (real as (...a: unknown[]) => unknown)(...args);
    if (typeof args[0] !== "string") drawn.cy = made as typeof drawn.cy;
    return made;
  }, real);
  return { default: keeping };
});
// jsdom has no canvas: the real cytoscape draws on a context that accepts every call.
HTMLCanvasElement.prototype.getContext = function (this: HTMLCanvasElement) {
  const state: Record<string, unknown> = {};
  return new Proxy(state, {
    get: (t, k: string) =>
      k in t
        ? t[k]
        : k === "measureText"
          ? () => ({ width: 10 })
          : k === "canvas"
            ? this
            : () => undefined,
    set: (t, k: string, v) => {
      t[k] = v;
      return true;
    },
  });
} as unknown as typeof HTMLCanvasElement.prototype.getContext;

const table = (id: number, tableName: string, withdrawn = false) => ({
  id,
  tableName,
  domainId: "sales",
  sourceId: "warehouse",
  schemaName: "public",
  columns: [],
  viewSql: null,
  withdrawn,
  sourceWithdrawn: false,
});
const rel = (id: number, source: number, target: number, withdrawn = false) => ({
  id,
  sourceTableId: source,
  targetTableId: target,
  sourceTableName: `t${source}`,
  targetTableName: `t${target}`,
  sourceDomainId: "sales",
  sourceColumn: "id",
  targetColumn: "id",
  cardinality: "many-to-one",
  cypherType: `R${id}`,
  viaTableId: null,
  withdrawn,
});
// Live: orders, customers and the line between them. Withdrawn: staging, with its line to orders,
// and archive, with its line to customers.
const LIVE_TABLES = [table(1, "orders"), table(2, "customers")];
const WITHDRAWN_TABLES = [table(7, "staging", true), table(10, "archive", true)];
const LIVE_RELS = [rel(11, 1, 2)];
const WITHDRAWN_RELS = [rel(12, 1, 7, true), rel(13, 2, 10, true)];

const reads = vi.hoisted(() => ({ withdrawn: [] as boolean[], stale: false, loading: false }));
// The two reads are cached apart: one may still list as live (put back) what the other has not read.
const STALE_TABLES = [...LIVE_TABLES, table(7, "staging")];
vi.mock("../../../hooks/useAdminQueries", () => ({
  useTables: ({ includeWithdrawn }: { includeWithdrawn: boolean }) => {
    reads.withdrawn.push(includeWithdrawn);
    return {
      tables: includeWithdrawn
        ? reads.stale
          ? STALE_TABLES
          : [...LIVE_TABLES, ...WITHDRAWN_TABLES]
        : LIVE_TABLES,
      loading: reads.loading,
    };
  },
  useAllRelationships: ({ includeWithdrawn }: { includeWithdrawn: boolean }) => {
    reads.withdrawn.push(includeWithdrawn);
    return {
      relationships: includeWithdrawn ? [...LIVE_RELS, ...WITHDRAWN_RELS] : LIVE_RELS,
      loading: false,
    };
  },
  useDomains: () => ({ domains: [{ id: "sales", description: "" }], loading: false }),
}));
vi.mock("../../../api/erdLayouts", () => ({
  fetchErdLayouts: async () => ({ layouts: [] }),
  fetchErdLayout: vi.fn(),
  saveErdLayout: vi.fn(),
  deleteErdLayout: vi.fn(),
}));
const NO_TAGS = vi.hoisted(() => ({ tagAssignments: [] }));
vi.mock("../../../hooks/useTagQueries", () => ({ useTagAssignments: () => NO_TAGS }));
const checkedDomains = vi.hoisted(() => new Set<string>());
vi.mock("../../../context/DomainFilterContext", () => ({
  useDomainFilter: () => ({ checkedDomains, domains: ["sales"], selectDomains: vi.fn() }),
}));
vi.mock("../../../mcp/screenState", () => ({ useScreenInputs: () => undefined }));
const auth = vi.hoisted(() => ({
  capabilities: [] as string[],
  selectedRoles: [] as { effectiveCapabilities: string[]; domain_access: string[] }[],
}));
vi.mock("../../../context/AuthContext", () => ({ useAuth: () => auth }));
vi.mock("../../list/panelLeave", () => ({ useLeaveGuard: () => (go: () => void) => go() }));

import { ErdView } from "../ErdView";

const REGISTRAR = ["table_registration", "create_relationship"];
function as(capabilities: string[]) {
  auth.capabilities = capabilities;
  auth.selectedRoles = [{ effectiveCapabilities: capabilities, domain_access: ["*"] }];
}

const has = (id: string) => (drawn.cy?.getElementById(id).length ?? 0) > 0;
const holds = (id: string) => waitFor(() => expect(has(id)).toBe(true));
const lacks = (id: string) => waitFor(() => expect(has(id)).toBe(false));

beforeEach(() => {
  drawn.cy = null;
  reads.withdrawn = [];
  reads.stale = false;
  reads.loading = false;
  localStorage.clear();
  as(REGISTRAR);
});

describe("an ERD opened on a withdrawn item", () => {
  it("on Relationships draws the withdrawn relationship and its ends, Show withdrawn off", async () => {
    render(<ErdView page="relationships" selected="12" />);
    await holds("r:12");
    expect(has("t:7")).toBe(true);
    expect(has("t:10")).toBe(false);
    expect(has("r:13")).toBe(false);
    expect(screen.getByTestId("erd-show-withdrawn")).not.toBeChecked();
  });

  it("on Tables draws the withdrawn table and its line to what is drawn, and no other", async () => {
    render(<ErdView page="tables" selected="7" />);
    await holds("t:7");
    await holds("r:12");
    expect(has("t:10")).toBe(false);
    expect(screen.getByTestId("erd-show-withdrawn")).not.toBeChecked();
  });

  it("draws it no more once its panel is closed", async () => {
    const { rerender } = render(<ErdView page="tables" selected="7" />);
    await holds("t:7");
    rerender(<ErdView page="tables" selected={null} />);
    await lacks("t:7");
    expect(has("t:1")).toBe(true);
  });

  it("keeps it, and only it, when Show withdrawn is turned on and off again", async () => {
    render(<ErdView page="tables" selected="7" />);
    await holds("t:7");
    fireEvent.click(screen.getByTestId("erd-show-withdrawn"));
    await holds("t:10");
    fireEvent.click(screen.getByTestId("erd-show-withdrawn"));
    await lacks("t:10");
    expect(has("t:7")).toBe(true);
  });

  it("settles when the two reads disagree on whether it is live", async () => {
    reads.stale = true;
    render(<ErdView page="tables" selected="7" />);
    await holds("t:7");
    expect(screen.getByTestId("erd-show-withdrawn")).not.toBeChecked();
  });

  it("reads nothing withdrawn for a live item", async () => {
    render(<ErdView page="tables" selected="1" />);
    await holds("t:1");
    expect(reads.withdrawn).not.toContain(true);
  });

  it("reads nothing withdrawn for a reader who may not preview it", async () => {
    as(["create_relationship"]);
    render(<ErdView page="relationships" selected="12" />);
    await holds("t:1");
    expect(reads.withdrawn).not.toContain(true);
    expect(has("t:7")).toBe(false);
  });
});

describe("an ERD whose reads are still out", () => {
  it("shows the page's own loading state, not a bare spinner at the top left", async () => {
    reads.loading = true;
    render(<ErdView page="tables" />);
    expect(await screen.findByTestId("page-loading")).toBeInTheDocument();
    expect(screen.queryByTestId("erd-view")).toBeNull();
  });
});

describe("the pointer", () => {
  const cursor = () => drawn.cy?.container().style.cursor;
  const over = (id: string) =>
    act(() =>
      drawn.cy?.getElementById(id).emit({ type: "mouseover", renderedPosition: { x: 10, y: 10 } }),
    );
  const out = (id: string) => act(() => drawn.cy?.getElementById(id).emit("mouseout"));

  it("is set by no graph stylesheet rule: cytoscape takes no cursor", () => {
    for (const rule of graphStylesheet(graphTokens(false)))
      expect(Object.keys(rule.style)).not.toContain("cursor");
  });

  it("is shown over a table and a line that open, and not once the pointer leaves", async () => {
    render(<ErdView page="tables" />);
    await holds("r:11");
    over("t:1");
    expect(cursor()).toBe("pointer");
    out("t:1");
    expect(cursor()).toBe("");
    over("r:11");
    expect(cursor()).toBe("pointer");
    out("r:11");
    expect(cursor()).toBe("");
  });

  it("is not shown over a domain, which a click collapses", async () => {
    render(<ErdView page="tables" />);
    await holds("d:sales");
    over("d:sales");
    expect(cursor()).toBe("");
  });

  it("is not shown over a table the reader may not open, and is over a line they may", async () => {
    as(["create_relationship"]);
    render(<ErdView page="relationships" />);
    await holds("r:11");
    over("t:1");
    expect(cursor()).toBe("");
    over("r:11");
    expect(cursor()).toBe("pointer");
  });
});
