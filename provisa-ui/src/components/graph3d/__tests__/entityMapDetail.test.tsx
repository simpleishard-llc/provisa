// Copyright (c) 2026 Kenneth Stott
// Canary: 5d2b7f90-1e6c-4a83-8f47-c9a0e35b61d8
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2450: the entity map's own detail panel offers the search for a record of the entity it is
// open on, whether the map is focused on that entity or draws every one, and of no other term.

import { beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen, within } from "../../../test-utils/render";

vi.mock("../../../api/entityGraph", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../api/entityGraph")>()),
  fetchStatingRelationships: async () => ({ relationships: [], hidden_count: 0 }),
}));
vi.mock("../../../context/AuthContext", () => ({ useAuth: () => ({ actingRoles: "analyst" }) }));
vi.mock("../useOntology", async (importOriginal) => {
  const term = (id: number, label: string, entity?: string) => ({
    id: `term:${id}`,
    type: "term",
    label,
    domains: ["sales"],
    status: "approved",
    ...(entity ? { entity } : {}),
  });
  const all = {
    nodes: [term(1, "pet", "resolved"), term(2, "owner", "resolved"), term(3, "breed")],
    edges: [{ id: "e1", a: "term:1", b: "term:3", kind: "term_edge", label: "KIND_OF" }],
  };
  return {
    ...(await importOriginal<typeof import("../useOntology")>()),
    useOntology: () => ({
      read: { all, error: null, done: true },
      drawn: all,
      query: () => ({ all, onScope: () => undefined, text: null, language: null }),
    }),
  };
});
vi.mock("../useFocusCatalog", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../useFocusCatalog")>()),
  useFocusCatalog: () => ({ options: [], error: null }),
}));
// The canvas, which jsdom cannot draw; the panel beside it is the real one.
vi.mock("../LaneStage", () => ({ LaneStage: () => <div data-testid="lanes" /> }));

import { EntityMap } from "../OntologyGraph";

const map = (focus: string | null, entity: string | null, asked = 0) => (
  <EntityMap
    focus={focus}
    entity={entity}
    asked={asked}
    onEntity={() => undefined}
    recordsOf={(name) => <span data-testid="find">{name}</span>}
  />
);

beforeEach(() => window.localStorage.clear());

describe("the entity map's detail panel", () => {
  it.each([
    ["focused on the entity", "pet"],
    ["drawing every entity", null],
  ])("offers the search for its records, %s", async (_how, focus) => {
    render(map(focus, "pet"));
    const panel = await screen.findByTestId("entity-map-side-panel");
    expect(within(panel).getByTestId("find")).toHaveTextContent("pet");
  });

  it("follows the entity chosen outside the map", async () => {
    const { rerender } = render(map("pet", "pet"));
    expect(await screen.findByTestId("find")).toHaveTextContent("pet");
    rerender(map("owner", "owner", 1));
    expect(await screen.findByTestId("find")).toHaveTextContent("owner");
  });

  it("offers none with no entity chosen", async () => {
    render(map(null, null));
    await screen.findByTestId("entity-map-side-panel");
    expect(screen.queryByTestId("find")).toBeNull();
  });
});
