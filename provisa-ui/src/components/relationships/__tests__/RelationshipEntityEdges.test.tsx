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
// identity feeds resolution and a lookup feeds attributes, neither yields edges; rules 2 and 3
// (amended 2026-12-03): a hierarchical or related relationship states edges under each confirmed
// term edge of its kind's type, served under its alias or type, and none until a steward confirms
// one. The own type with its INVERSE_OF_ name and the name conflict are retired by rule 3 and
// 06a9b8609d; a changed kind reads them again.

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
  row_entity: "person",
  end_entity: "company",
  term_edge_type: "RELATED_TO",
  state: "confirmed",
  edges: [{ edge_type: "WORKS_FOR", from_entity: "person", to_entity: "company" }],
  ...over,
});

beforeEach(() => vi.clearAllMocks());

describe("RelationshipEntityEdges", () => {
  it("names the confirmed term edge's alias a related relationship's edges carry", async () => {
    api.fetchRelationshipEdges.mockResolvedValue({
      relation_kind: "related",
      relation_kind_confirmed: true,
      edges: edges({}),
    });
    render(<RelationshipEntityEdges id="employer" kind="related" />);
    const line = await screen.findByTestId("relationship-entity-edges");
    expect(line.textContent).toContain("From person to company, under its confirmed term edge");
    expect(line.textContent).toContain("WORKS_FOR");
    expect(line.textContent).not.toContain("INVERSE_OF");
  });

  it("says it yields no edges until a steward confirms its term edge", async () => {
    api.fetchRelationshipEdges.mockResolvedValue({
      relation_kind: "related",
      relation_kind_confirmed: true,
      edges: edges({ state: "unconfirmed", edges: [] }),
    });
    render(<RelationshipEntityEdges id="employer" kind="related" />);
    const line = await screen.findByTestId("relationship-entity-edges");
    expect(line.textContent).toContain("confirms the RELATED_TO term edge");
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

  it("names the PART_OF term edge a hierarchical relationship's edges carry", async () => {
    api.fetchRelationshipEdges.mockResolvedValue({
      relation_kind: "hierarchical",
      relation_kind_confirmed: true,
      edges: edges({
        term_edge_type: "PART_OF",
        edges: [{ edge_type: "PART_OF", from_entity: "person", to_entity: "company" }],
      }),
    });
    render(<RelationshipEntityEdges id="employer" kind="hierarchical" />);
    const line = await screen.findByTestId("relationship-entity-edges");
    expect(line.textContent).toContain("From person to company, under its confirmed term edge");
    expect(line.textContent).toContain("PART_OF");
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
