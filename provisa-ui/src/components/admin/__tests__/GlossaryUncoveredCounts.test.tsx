// Copyright (c) 2026 SimpleIsHard LLC
// Canary: 6b0e9d42-3a71-4c58-b2f6-d184e7a3c925
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2281 rule 8: the term edge list shows, per pair of terms, the live count of table
// relationships between them that no term edge covers, rolled up from narrower terms, each count
// opening its list. A term with uncovered relationships and no edge yet is listed too.

import { describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen } from "../../../test-utils/render";
import i18n from "../../../i18n";
import type { GlossaryEdge, GlossaryTermDetail, UncoveredWith } from "../../../api/glossary";
import { GlossaryRelationships } from "../GlossaryRelationships";

// A viewer holding the relationships page's right: each relationship is drawn as a link.
vi.mock("../../../context/AuthContext", () => ({
  useAuth: () => ({ capabilities: ["table_registration"] }),
}));

const t = i18n.getFixedT("en");

const edge: GlossaryEdge = {
  term_id: 2,
  rel_type: "RELATED_TO",
  alias: null,
  status: "proposed",
  name: "customer",
  domains: ["sales"],
};

const detail = (uncovered: UncoveredWith[]) =>
  ({
    id: 1,
    name: "order",
    domains: ["sales"],
    edges_out: [edge],
    edges_in: [],
    table_relationships: [],
    edges_rejected: [],
    uncovered,
  }) as unknown as GlossaryTermDetail;

const view = (shown: GlossaryTermDetail) => (
  <GlossaryRelationships
    detail={shown}
    canEdit={false}
    relEditMode={false}
    relTypeOptions={[]}
    otherTermOptions={[]}
    edgeTermId={null}
    setEdgeTermId={() => undefined}
    edgeRelType={null}
    setEdgeRelType={() => undefined}
    edgeFlipped={false}
    setEdgeFlipped={() => undefined}
    navigateToTerm={vi.fn()}
    act={async (fn) => fn()}
    relLabel={(_o, relType) => relType}
    t={t}
    retypeGlossaryEdge={vi.fn()}
    removeGlossaryEdge={vi.fn()}
    addGlossaryEdge={vi.fn()}
  />
);

describe("uncovered table relationships on the term edge list", () => {
  it("counts each pair beside its edge and opens the list", async () => {
    render(
      view(
        detail([
          { term_id: 2, name: "customer", count: 2, relationships: ["order-customer"] },
          { term_id: 7, name: "party", count: 3, relationships: ["order-supplier"] },
        ]),
      ),
    );
    const count = screen.getByTestId("glossary-edge-out-uncovered-2-RELATED_TO");
    expect(count).toHaveTextContent("2");
    fireEvent.click(count);
    expect(
      await screen.findByTestId("glossary-edge-out-uncovered-2-RELATED_TO-order-customer"),
    ).toHaveTextContent("order-customer");
    expect(screen.getByTestId("glossary-edge-out-uncovered-2-RELATED_TO-hidden")).toHaveTextContent(
      "1 more you cannot read",
    );
    // A term with uncovered relationships and no term edge yet has its own row.
    expect(screen.getByTestId("glossary-uncovered-7")).toHaveTextContent("no term edge");
    expect(screen.getByTestId("glossary-uncovered-link-7")).toHaveTextContent("party");
    expect(screen.getByTestId("glossary-uncovered-count-7")).toHaveTextContent("3");
  });

  it("shows no count where nothing is uncovered", () => {
    render(view(detail([])));
    expect(screen.queryByTestId("glossary-edge-out-uncovered-2-RELATED_TO")).toBeNull();
  });
});
