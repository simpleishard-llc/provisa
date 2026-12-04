// Copyright (c) 2026 Kenneth Stott
// Canary: 6a9e2d47-1b38-4c05-9f7e-3d8b0c5a2e14
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2281 (amended 2026-12-01): a relationship's form shows the entity edges its kind yields: an
// identity feeds resolution and yields none; an association yields edges under its own type, or
// none while its own name also names edges between other entities; a changed kind reads them
// again. Rule 11 (amended 2026-12-03): the unification review is retired, so nothing links to it.

import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen } from "../../../test-utils/render";
import type { RelationshipEdges } from "../../../api/entityGraph";

const auth = vi.hoisted(() => ({ capabilities: ["glossary_read"] as string[] }));
vi.mock("../../../context/AuthContext", () => ({ useAuth: () => auth }));

const api = vi.hoisted(() => ({ fetchRelationshipEdges: vi.fn() }));
vi.mock("../../../api/entityGraph", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../api/entityGraph")>()),
  ...api,
}));

import { RelationshipEntityEdges } from "../RelationshipEntityEdges";

const edges = (over: Partial<RelationshipEdges>): RelationshipEdges => ({
  relationship_id: "employer",
  alias: null,
  domain_id: "hr",
  table_id: 2,
  table_name: "staff",
  source_column: "employer",
  target_table_id: 1,
  target_table_name: "companies",
  target_column: "name",
  cardinality: "many-to-one",
  relation_kind_confirmed: true,
  row_entity: "person",
  end_entity: "company",
  own_type: "WORKS_FOR",
  own_inverse: "INVERSE_OF_WORKS_FOR",
  own_name: "WORKS_FOR",
  state: "own",
  edge_type: "WORKS_FOR",
  ...over,
});

beforeEach(() => vi.clearAllMocks());

describe("RelationshipEntityEdges", () => {
  // REQ-2371 (amended 2026-12-02): an association -- hierarchical or related since amended
  // 2026-12-03 -- is an edge under its own name and inverse.
  it("names the own type a related relationship's edges carry, with its inverse", async () => {
    api.fetchRelationshipEdges.mockResolvedValue({
      relation_kind: "related",
      relation_kind_confirmed: true,
      edges: edges({}),
    });
    render(<RelationshipEntityEdges id="employer" kind="related" />);
    const line = await screen.findByTestId("relationship-entity-edges");
    expect(line.textContent).toContain("From person to company, under its own name");
    expect(line.textContent).toContain("WORKS_FOR");
    expect(line.textContent).toContain("INVERSE_OF_WORKS_FOR");
    expect(screen.queryByTestId("relationship-entity-edges-review")).toBeNull();
  });

  it("says an own name naming edges between other entities yields no edges", async () => {
    api.fetchRelationshipEdges.mockResolvedValue({
      relation_kind: "related",
      relation_kind_confirmed: true,
      edges: edges({ state: "conflict", edge_type: null, own_type: null, own_inverse: null }),
    });
    render(<RelationshipEntityEdges id="employer" kind="related" />);
    const line = await screen.findByTestId("relationship-entity-edges");
    expect(line.textContent).toContain(
      "Its own name WORKS_FOR also names edges between other entities",
    );
    expect(screen.queryByTestId("relationship-entity-edges-review")).toBeNull();
  });

  // REQ-2371 (amended 2026-12-03, a third kind, lookup): a lookup feeds attributes, never edges.
  it("says a lookup feeds attributes and yields no edges", async () => {
    api.fetchRelationshipEdges.mockResolvedValue({
      relation_kind: "lookup",
      relation_kind_confirmed: true,
      edges: null,
    });
    render(<RelationshipEntityEdges id="status" kind="lookup" />);
    expect((await screen.findByTestId("relationship-entity-edges")).textContent).toContain(
      "A lookup relationship: it feeds the referencing entity's attributes and yields no edges.",
    );
  });

  it("names the own type a hierarchical relationship's edges carry", async () => {
    api.fetchRelationshipEdges.mockResolvedValue({
      relation_kind: "hierarchical",
      relation_kind_confirmed: true,
      edges: edges({}),
    });
    render(<RelationshipEntityEdges id="employer" kind="hierarchical" />);
    const line = await screen.findByTestId("relationship-entity-edges");
    expect(line.textContent).toContain("From person to company, under its own name");
  });

  it("says an identity yields no edges, read again when the kind changes", async () => {
    api.fetchRelationshipEdges.mockResolvedValue({
      relation_kind: "identity",
      relation_kind_confirmed: true,
      edges: null,
    });
    const { rerender } = render(<RelationshipEntityEdges id="employer" kind="related" />);
    expect((await screen.findByTestId("relationship-entity-edges")).textContent).toContain(
      "identity",
    );
    rerender(<RelationshipEntityEdges id="employer" kind="identity" />);
    await screen.findByTestId("relationship-entity-edges");
    expect(api.fetchRelationshipEdges).toHaveBeenCalledTimes(2);
  });
});
