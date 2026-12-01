// Copyright (c) 2026 Kenneth Stott
// Canary: c2e94a07-8b13-4f5d-9e60-1a7d3b58f2c4
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2281 (amended 2026-11-30, 2026-12-01): the entity graph on the Entities page. Asserted here:
// the list of relationship types (ends, inverse, hierarchical and transitive); + Type only for a
// steward of the Entities domain, which adds a type; the declarations, each naming a registered
// relationship, with their typing by kind value and the count of those in domains the reader cannot
// read; + Declaration names a registered relationship and maps its kind column to types, and says
// when it went to the domain's stewards as a request. The fixtures are the shapes
// GET /admin/entity-graph/declarations returns (entity_graph_router.list_declarations).

import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, within } from "../../../test-utils/render";
import userEvent from "@testing-library/user-event";
import type { EdgeDeclaration, EdgeType } from "../../../api/entityGraph";

const api = vi.hoisted(() => ({
  fetchEdgeTypes: vi.fn(),
  fetchEdgeDeclarations: vi.fn(),
  createEdgeType: vi.fn(),
  removeEdgeType: vi.fn(),
  declareEdges: vi.fn(),
  withdrawEdges: vi.fn(),
}));
vi.mock("../../../api/entityGraph", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../api/entityGraph")>()),
  ...api,
}));
const fetchEntities = vi.hoisted(() =>
  vi.fn(async () => ({ can_create: true, entities: [{ name: "lei" }] })),
);
vi.mock("../../../api/entities", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../api/entities")>()),
  fetchEntities,
}));

import { EntityGraphSection } from "../EntityGraphSection";

const PARENT: EdgeType = {
  name: "parent_of",
  from_entity: "lei",
  to_entity: "lei",
  inverse_name: "child_of",
  hierarchical: true,
  transitive: true,
  description: null,
  cypher_type: "PARENT_OF",
};

const LEVEL2: EdgeDeclaration = {
  id: 4,
  relationship_id: "rel-9",
  table_id: 21,
  table_name: "level2",
  domain_id: "gleif",
  source_column: "parent",
  target_table_id: 20,
  target_table_name: "level1",
  target_column: "lei",
  edge_type: null,
  kind_column: "kind",
  kind_map: { IS_DIRECTLY_CONSOLIDATED_BY: "parent_of" },
  valid_from_column: null,
  valid_to_column: null,
  declared_by: "steward",
  can_withdraw: true,
};

const SCAN = { state: "built" as const, refreshed_at: null, domains: [], error: null };

function serve(canCreate: boolean) {
  api.fetchEdgeTypes.mockResolvedValue({ can_create: canCreate, types: [PARENT], scan: SCAN });
  api.fetchEdgeDeclarations.mockResolvedValue({
    declarations: [LEVEL2],
    hidden_count: 2,
    relationships: [
      {
        id: "rel-9",
        domain_id: "gleif",
        table_id: 21,
        table_name: "level2",
        source_column: "parent",
        target_table_id: 20,
        target_table_name: "level1",
        target_column: "lei",
        columns: [
          { name: "child", data_type: "varchar" },
          { name: "kind", data_type: "varchar" },
          { name: "parent", data_type: "varchar" },
        ],
      },
    ],
  });
}

beforeEach(() => {
  vi.clearAllMocks();
});

/** Open the select ``testId`` and pick its option ``name`` (each select keeps its own list). */
async function choose(user: ReturnType<typeof userEvent.setup>, testId: string, name: string) {
  const input = await screen.findByTestId(testId);
  await user.click(input);
  const listbox = document.getElementById(input.getAttribute("aria-controls") ?? "");
  expect(listbox).not.toBeNull();
  await user.click(within(listbox as HTMLElement).getByRole("option", { name, hidden: true }));
}

describe("EntityGraphSection", () => {
  it("lists the relationship types and the declarations", async () => {
    serve(false);
    render(<EntityGraphSection />);
    const row = await screen.findByTestId("entity-graph-type-parent_of");
    expect(within(row).getByText("child_of")).toBeInTheDocument();
    expect(within(row).getByText("Hierarchical")).toBeInTheDocument();
    expect(within(row).getByText("Transitive")).toBeInTheDocument();
    const declared = screen.getByTestId("entity-graph-declaration-4");
    expect(within(declared).getByText("gleif.level2")).toBeInTheDocument();
    expect(within(declared).getByText("parent → level1.lei")).toBeInTheDocument();
    expect(within(declared).getByText("IS_DIRECTLY_CONSOLIDATED_BY")).toBeInTheDocument();
    expect(screen.getByText("Declarations in domains you cannot read: 2")).toBeInTheDocument();
    // Not a steward of the Entities domain: no + Type, no removing a type.
    expect(screen.queryByTestId("entity-graph-type-add")).toBeNull();
    expect(screen.queryByTestId("entity-graph-type-remove-parent_of")).toBeNull();
  });

  it("adds a relationship type for a steward", async () => {
    serve(true);
    api.createEdgeType.mockResolvedValue({ name: "owns" });
    const user = userEvent.setup();
    render(<EntityGraphSection />);
    await user.click(await screen.findByTestId("entity-graph-type-add"));
    await user.type(screen.getByTestId("entity-graph-type-name"), "owns");
    await user.type(screen.getByTestId("entity-graph-type-inverse"), "owned_by");
    await choose(user, "entity-graph-type-from", "lei");
    await choose(user, "entity-graph-type-to", "lei");
    await user.click(screen.getByTestId("entity-graph-type-submit"));
    expect(api.createEdgeType).toHaveBeenCalledWith({
      name: "owns",
      inverse_name: "owned_by",
      from_entity: "lei",
      to_entity: "lei",
      hierarchical: false,
      transitive: false,
      description: null,
    });
    expect(await screen.findByText("Relationship type owns added.")).toBeInTheDocument();
  });

  it("declares a kind column mapped to types, and says when it went as a request", async () => {
    serve(false);
    api.declareEdges.mockResolvedValue({ requested: 17 });
    const user = userEvent.setup();
    render(<EntityGraphSection />);
    await user.click(await screen.findByTestId("entity-graph-declaration-add"));
    await choose(user, "entity-graph-declaration-relationship", "gleif.level2.parent → level1.lei");
    await choose(user, "entity-graph-declaration-typing", "A kind column");
    await choose(user, "entity-graph-declaration-kind", "kind (varchar)");
    await user.type(screen.getByTestId("entity-graph-kind-value-0"), "IS_DIRECTLY_CONSOLIDATED_BY");
    await choose(user, "entity-graph-kind-type-0", "parent_of");
    await user.click(screen.getByTestId("entity-graph-declaration-submit"));
    expect(api.declareEdges).toHaveBeenCalledWith({
      relationship_id: "rel-9",
      edge_type: null,
      kind_column: "kind",
      kind_map: { IS_DIRECTLY_CONSOLIDATED_BY: "parent_of" },
    });
    expect(
      await screen.findByText("Request #17 sent to the domain's stewards."),
    ).toBeInTheDocument();
  });
});
