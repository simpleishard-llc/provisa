// Copyright (c) 2026 Kenneth Stott
// Canary: 4e9b2c71-8d3a-4f56-b0e2-7a1c5d9f3e68
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2368: the ontology's read budget is the drawn cap of the view's graph, per view. A fixed
// read budget of 500 cut the read before 2D's cap (1500) or 3D's (600) applied, so 2D could never
// draw 1500 nodes. The read keeps up to its view's cap and, past it, the count is said.

import { act } from "react";
import { renderHook, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import "../../../i18n";
import i18n from "../../../i18n";
import type { GraphData, LayerId, QueryScope } from "../graphModel";
import { WHOLE } from "../ontologyPresets";
import { GRAPH_NODE_CAPS } from "../../provisa-graph/cap";
import { reader, server, world, type World } from "./termServer";

vi.mock("../../../context/AuthContext", () => ({ useAuth: () => ({ actingRoles: "analyst" }) }));
const wire = vi.hoisted(() => ({
  read: null as null | ((q: string) => Promise<unknown>),
}));
vi.mock("../../../api/metaGraph", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../api/metaGraph")>()),
  metaReader: async () => reader(),
  dataGraphql: async (q: string) => wire.read!(q),
}));

import { loadOntology, useOntology } from "../useOntology";

/** ``n`` unlinked terms bound to no column, in the sales domain: each read is one node drawn. */
const terms = (n: number): World =>
  world({
    products: [],
    tables: [],
    terms: Array.from({ length: n }, (_, i) => ({ id: i + 1, name: `term ${i + 1}`, columns: [] })),
    links: [],
  });

/** The whole ontology's terms in the sales domain, drawn in 2D (``lanes``) or 3D. */
const scope = (lanes: boolean): QueryScope => ({
  layers: new Set<LayerId>(["ontology"]),
  domains: ["sales"],
  edgeTypes: [],
  hiddenStatuses: [],
  orphans: true,
  tags: [],
  sensitivities: [],
  search: [],
  focus: null,
  depth: Infinity,
  products: false,
  lanes,
});

const EMPTY: GraphData = { nodes: [], edges: [] };

describe("the ontology read budget follows the drawn cap of the view (REQ-2368)", () => {
  it.each([
    ["2D", true, GRAPH_NODE_CAPS.ontology2d],
    ["3D", false, GRAPH_NODE_CAPS.ontology3d],
  ])("%s reads up to its cap", async (_view, lanes, cap) => {
    wire.read = server(terms(cap)).read;
    const loaded = await loadOntology("analyst", scope(lanes));
    if (loaded === null || loaded.over !== undefined) throw new Error("not read to its cap");
    expect(loaded.data.nodes.filter((n) => n.type === "term")).toHaveLength(cap);
  });

  it.each([
    ["2D", true, GRAPH_NODE_CAPS.ontology2d],
    ["3D", false, GRAPH_NODE_CAPS.ontology3d],
  ])("%s past its cap is not read, and the count is said", async (_view, lanes, cap) => {
    wire.read = server(terms(cap + 1)).read;
    const loaded = await loadOntology("analyst", scope(lanes));
    expect(loaded).toMatchObject({ over: cap + 1 });
  });
});

describe("the view's notice past its cap (REQ-2368)", () => {
  beforeEach(() => {
    wire.read = server(terms(GRAPH_NODE_CAPS.ontology3d + 1)).read;
  });

  it("3D past its cap draws nothing and says how many nodes the view holds", async () => {
    const { result } = renderHook(() => useOntology(WHOLE, true));
    act(() => result.current.query(EMPTY).onScope(scope(false)));
    const count = GRAPH_NODE_CAPS.ontology3d + 1;
    await waitFor(() =>
      expect(result.current.query(EMPTY).notice).toBe(i18n.t("graph3d.overBudget", { count })),
    );
    expect(result.current.drawn.nodes).toHaveLength(0);
  });

  it("2D draws the same terms, within its own cap, with no notice", async () => {
    const { result } = renderHook(() => useOntology(WHOLE, true));
    act(() => result.current.query(EMPTY).onScope(scope(true)));
    await waitFor(() =>
      expect(result.current.drawn.nodes.filter((n) => n.type === "term")).toHaveLength(
        GRAPH_NODE_CAPS.ontology3d + 1,
      ),
    );
    expect(result.current.query(EMPTY).notice).toBeNull();
  });
});
