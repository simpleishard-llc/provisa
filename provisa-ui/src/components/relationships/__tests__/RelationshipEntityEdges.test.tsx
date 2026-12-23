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
// identity feeds resolution and a lookup feeds attributes, neither yields edges; a hierarchical or
// related relationship between two entities is an entity edge by itself, under its own name, with no
// term edge to confirm (amended 2026-12-23); a changed kind reads them again.

import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen } from "../../../test-utils/render";
import type { RelationshipEdge } from "../../../api/entityGraph";

const auth = vi.hoisted(() => ({ capabilities: ["glossary_read"] as string[] }));
vi.mock("../../../context/AuthContext", () => ({ useAuth: () => auth }));

const api = vi.hoisted(() => ({ fetchRelationshipEdges: vi.fn() }));
vi.mock("../../../api/entityGraph", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../api/entityGraph")>()),
  ...api,
}));

import { RelationshipEntityEdges } from "../RelationshipEntityEdges";

const edge = (edge_type: string): RelationshipEdge[] => [
  { edge_type, from_entity: "person", to_entity: "company" },
];

beforeEach(() => vi.clearAllMocks());

describe("RelationshipEntityEdges", () => {
  it("names a related relationship's edges by the relationship", async () => {
    api.fetchRelationshipEdges.mockResolvedValue({
      relation_kind: "related",
      relation_kind_confirmed: true,
      edges: edge("WORKS_FOR"),
    });
    render(<RelationshipEntityEdges id="employer" kind="related" />);
    const line = await screen.findByTestId("relationship-entity-edges");
    expect(line.textContent?.trim()).toBe("From person to company: WORKS_FOR");
  });

  it("says a related relationship whose ends are not both entities yields no edges", async () => {
    api.fetchRelationshipEdges.mockResolvedValue({
      relation_kind: "related",
      relation_kind_confirmed: true,
      edges: null,
    });
    render(<RelationshipEntityEdges id="employer" kind="related" />);
    expect((await screen.findByTestId("relationship-entity-edges")).textContent).toBe(
      "Its ends do not both resolve to entities, so it yields no edges.",
    );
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

  it("names a hierarchical relationship's edges by the relationship", async () => {
    api.fetchRelationshipEdges.mockResolvedValue({
      relation_kind: "hierarchical",
      relation_kind_confirmed: true,
      edges: edge("REPORTS_TO"),
    });
    render(<RelationshipEntityEdges id="employer" kind="hierarchical" />);
    const line = await screen.findByTestId("relationship-entity-edges");
    expect(line.textContent?.trim()).toBe("From person to company: REPORTS_TO");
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
