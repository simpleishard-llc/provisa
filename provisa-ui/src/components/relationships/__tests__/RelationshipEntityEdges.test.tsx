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
// identity feeds resolution and yields none; an association yields edges of its type, or waits in
// the entity relationship review (linked); a changed kind reads them again.

import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen } from "../../../test-utils/render";
import type { EdgeReviewItem } from "../../../api/entityGraph";

const auth = vi.hoisted(() => ({ capabilities: ["glossary_read"] as string[] }));
vi.mock("../../../context/AuthContext", () => ({ useAuth: () => auth }));

const api = vi.hoisted(() => ({ fetchRelationshipEdges: vi.fn() }));
vi.mock("../../../api/entityGraph", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../api/entityGraph")>()),
  ...api,
}));

import { RelationshipEntityEdges } from "../RelationshipEntityEdges";

const edges = (over: Partial<EdgeReviewItem>): EdgeReviewItem => ({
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
  options: ["EMPLOYED_BY"],
  state: "rule",
  edge_type: "EMPLOYED_BY",
  guess: null,
  guess_inverse: null,
  confidence: null,
  guess_error: null,
  signals: null,
  score: null,
  auto_undone: false,
  reason: null,
  ...over,
});

beforeEach(() => vi.clearAllMocks());

describe("RelationshipEntityEdges", () => {
  it("names the type an association's edges carry", async () => {
    api.fetchRelationshipEdges.mockResolvedValue({
      relation_kind: "association",
      relation_kind_confirmed: true,
      edges: edges({}),
    });
    render(<RelationshipEntityEdges id="employer" kind="association" />);
    const line = await screen.findByTestId("relationship-entity-edges");
    expect(line.textContent).toContain("From person to company");
    expect(line.textContent).toContain("EMPLOYED_BY");
  });

  it("links an association waiting for a type to the review", async () => {
    api.fetchRelationshipEdges.mockResolvedValue({
      relation_kind: "association",
      relation_kind_confirmed: false,
      edges: edges({ state: "review", edge_type: null, options: [] }),
    });
    auth.capabilities = ["glossary_read"];
    render(<RelationshipEntityEdges id="employer" kind="association" />);
    expect(await screen.findByTestId("relationship-entity-edges-review")).toHaveAttribute(
      "href",
      "/context/entities?tab=review",
    );
  });

  it("says an identity yields no edges, read again when the kind changes", async () => {
    api.fetchRelationshipEdges.mockResolvedValue({
      relation_kind: "identity",
      relation_kind_confirmed: true,
      edges: null,
    });
    const { rerender } = render(<RelationshipEntityEdges id="employer" kind="association" />);
    expect((await screen.findByTestId("relationship-entity-edges")).textContent).toContain(
      "identity",
    );
    rerender(<RelationshipEntityEdges id="employer" kind="identity" />);
    await screen.findByTestId("relationship-entity-edges");
    expect(api.fetchRelationshipEdges).toHaveBeenCalledTimes(2);
  });
});
