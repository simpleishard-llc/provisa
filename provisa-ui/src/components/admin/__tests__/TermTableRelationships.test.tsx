// Copyright (c) 2026 Kenneth Stott
// Canary: 41f0c7de-95b3-4a18-8e62-7d3b0a9c5f14
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2281 (amended 2026-12-23, THE GLOSSARY SAYS WHAT THINGS MEAN, THE TABLES SAY HOW THEY
// CONNECT): a term's page lists the relationships its tables take part in, by their own names and
// with the table or junction each comes from, marked as coming from the data, with nothing to
// approve.

import { describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, within } from "../../../test-utils/render";
import i18n from "../../../i18n";
import type { GlossaryTermDetail, TableRelationship } from "../../../api/glossary";
import { GlossaryRelationships } from "../GlossaryRelationships";

vi.mock("../../../context/AuthContext", () => ({
  useAuth: () => ({ capabilities: ["create_relationship", "table_registration"] }),
}));

const table = (table_id: number, table_name: string) => ({
  table_id,
  table_name,
  alias: null,
  domain_id: "pet-store",
});

const treatedBy: TableRelationship = {
  id: "pets-vets",
  name: "TREATED_BY",
  source: { ...table(1, "pets"), term: { id: 10, name: "pet" } },
  target: { ...table(2, "vets"), term: { id: 20, name: "vet" } },
  from: table(3, "pet_visits"),
};
const ungrounded: TableRelationship = {
  id: "pets-notes",
  name: "HAS_NOTE",
  source: { ...table(1, "pets"), term: { id: 10, name: "pet" } },
  target: { ...table(4, "notes"), term: null },
  from: table(4, "notes"),
};

const navigateToTerm = vi.fn();

const view = (table_relationships: TableRelationship[], editing = false) => (
  <GlossaryRelationships
    detail={
      {
        id: 10,
        name: "pet",
        domains: ["pet-store"],
        edges_out: [],
        edges_in: [],
        edges_rejected: [],
        uncovered: [],
        table_relationships,
      } as unknown as GlossaryTermDetail
    }
    canEdit
    relEditMode={editing}
    relTypeOptions={[]}
    otherTermOptions={[]}
    edgeTermId={null}
    setEdgeTermId={() => undefined}
    edgeRelType={null}
    setEdgeRelType={() => undefined}
    edgeFlipped={false}
    setEdgeFlipped={() => undefined}
    navigateToTerm={navigateToTerm}
    act={async (fn) => fn()}
    relLabel={(_o, relType) => relType}
    t={i18n.getFixedT("en")}
    retypeGlossaryEdge={vi.fn()}
    removeGlossaryEdge={vi.fn()}
    addGlossaryEdge={vi.fn()}
    confirmGlossaryEdge={vi.fn()}
    rejectGlossaryEdge={vi.fn()}
  />
);

describe("a term's table relationships", () => {
  it("lists each by its own name with where it comes from, and nothing to approve", () => {
    render(view([treatedBy, ungrounded]));
    const list = screen.getByTestId("glossary-table-relationships");
    expect(list).toHaveTextContent("From the data");
    const row = screen.getByTestId("glossary-table-relationship-pets-vets");
    expect(row).toHaveTextContent(/pet.*TREATED_BY.*vet.*from pet_visits/);
    expect(within(row).getByRole("link", { name: "TREATED_BY" })).toBeInTheDocument();
    // An end whose table grounds no term is named by its table.
    expect(screen.getByTestId("glossary-table-relationship-pets-notes")).toHaveTextContent(
      /pet.*HAS_NOTE.*notes.*from notes/,
    );
    expect(within(list).queryByRole("button")).toBeNull();
    // The page does not also say there are none.
    expect(screen.queryByText("No relationships.")).toBeNull();
  });

  it("opens the other term", () => {
    render(view([treatedBy]));
    fireEvent.click(screen.getByRole("link", { name: "vet" }));
    expect(navigateToTerm).toHaveBeenCalledWith(20);
  });

  it("is not listed where there are none, nor in the form, which edits term edges", () => {
    const { unmount } = render(view([]));
    expect(screen.queryByTestId("glossary-table-relationships")).toBeNull();
    expect(screen.getByText("No relationships.")).toBeInTheDocument();
    unmount();
    render(view([treatedBy], true));
    expect(screen.queryByTestId("glossary-table-relationships")).toBeNull();
  });
});
