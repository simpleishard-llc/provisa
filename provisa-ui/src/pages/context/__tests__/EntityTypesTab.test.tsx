// Copyright (c) 2026 Kenneth Stott
// Canary: c2e94a07-8b13-4f5d-9e60-1a7d3b58f2c4
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2281 (amended 2026-12-01): the Entities page's Relationship types tab. Asserted here: the
// list of relationship types (ends, each linking to its entity, inverse, hierarchical and
// transitive); + Type only for a steward of the Entities domain, which adds a type; and no edge
// declarations, since edges follow from relationship kinds.

import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, within } from "../../../test-utils/render";
import userEvent from "@testing-library/user-event";
import type { EdgeType } from "../../../api/entityGraph";

const auth = vi.hoisted(() => ({ capabilities: ["glossary_read"], role: { id: "analyst" } }));
vi.mock("../../../context/AuthContext", () => ({ useAuth: () => auth }));

const api = vi.hoisted(() => ({
  fetchEdgeTypes: vi.fn(),
  createEdgeType: vi.fn(),
  removeEdgeType: vi.fn(),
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

import { EntityTypesTab } from "../EntityTypesTab";

const PARENT: EdgeType = {
  name: "PARENT_OF",
  from_entity: "lei",
  to_entity: "lei",
  inverse_name: "CHILD_OF",
  hierarchical: true,
  transitive: true,
  description: null,
  cypher_type: "PARENT_OF",
};

const SCAN = {
  state: "built" as const,
  refreshed_at: null,
  built_at: null,
  domains: [],
  error: null,
};

function serve(canCreate: boolean) {
  api.fetchEdgeTypes.mockResolvedValue({ can_create: canCreate, types: [PARENT], scan: SCAN });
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

describe("EntityTypesTab", () => {
  it("lists the relationship types and declares no edges", async () => {
    serve(false);
    render(<EntityTypesTab />);
    const row = await screen.findByTestId("entity-graph-type-PARENT_OF");
    expect(within(row).getByText("CHILD_OF")).toBeInTheDocument();
    expect(within(row).getByText("Hierarchical")).toBeInTheDocument();
    expect(within(row).getByText("Transitive")).toBeInTheDocument();
    // Each end links to its entity's panel.
    const ends = within(row).getAllByRole("link", { name: "lei" });
    expect(ends.map((a) => a.getAttribute("href"))).toEqual([
      "/context/entities?entity=lei",
      "/context/entities?entity=lei",
    ]);
    // Edges follow from relationship kinds: nothing here declares one.
    expect(screen.queryByTestId("entity-graph-declarations")).toBeNull();
    expect(screen.queryByTestId("entity-graph-declaration-add")).toBeNull();
    // Not a steward of the Entities domain: no + Type, no removing a type.
    expect(screen.queryByTestId("entity-graph-type-add")).toBeNull();
    expect(screen.queryByTestId("entity-graph-type-remove-PARENT_OF")).toBeNull();
  });

  it("adds a relationship type for a steward", async () => {
    serve(true);
    api.createEdgeType.mockResolvedValue({ name: "OWNS" });
    const user = userEvent.setup();
    render(<EntityTypesTab />);
    await user.click(await screen.findByTestId("entity-graph-type-add"));
    await user.type(screen.getByTestId("entity-graph-type-name"), "OWNS");
    await user.type(screen.getByTestId("entity-graph-type-inverse"), "OWNED_BY");
    await choose(user, "entity-graph-type-from", "lei");
    await choose(user, "entity-graph-type-to", "lei");
    await user.click(screen.getByTestId("entity-graph-type-submit"));
    expect(api.createEdgeType).toHaveBeenCalledWith({
      name: "OWNS",
      inverse_name: "OWNED_BY",
      from_entity: "lei",
      to_entity: "lei",
      hierarchical: false,
      transitive: false,
      description: null,
    });
    expect(await screen.findByText("Relationship type OWNS added.")).toBeInTheDocument();
  });

  // REQ-2371 (amended 2026-12-02): names are Cypher relationship types, a type and its inverse
  // one type with two names, each unique across every type's names and inverses.
  it("refuses a name not in upper snake case, an inverse equal to it, or a name taken", async () => {
    serve(true);
    const user = userEvent.setup();
    render(<EntityTypesTab />);
    await user.click(await screen.findByTestId("entity-graph-type-add"));
    const name = screen.getByTestId("entity-graph-type-name");
    const inverse = screen.getByTestId("entity-graph-type-inverse");
    await user.type(name, "owns");
    await user.type(inverse, "owned by");
    await choose(user, "entity-graph-type-from", "lei");
    await choose(user, "entity-graph-type-to", "lei");
    await user.click(screen.getByTestId("entity-graph-type-submit"));
    expect(api.createEdgeType).not.toHaveBeenCalled();
    expect(await screen.findAllByText("Use upper snake case, such as PARENT_OF.")).toHaveLength(2);

    await user.clear(name);
    await user.type(name, "OWNS");
    await user.clear(inverse);
    await user.type(inverse, "OWNS");
    await user.click(screen.getByTestId("entity-graph-type-submit"));
    expect(await screen.findByText("The inverse needs a name of its own.")).toBeInTheDocument();
    expect(api.createEdgeType).not.toHaveBeenCalled();

    await user.clear(inverse);
    await user.type(inverse, "CHILD_OF");
    await user.click(screen.getByTestId("entity-graph-type-submit"));
    expect(
      await screen.findByText("CHILD_OF already names relationship type PARENT_OF."),
    ).toBeInTheDocument();
    expect(api.createEdgeType).not.toHaveBeenCalled();
  });
});
