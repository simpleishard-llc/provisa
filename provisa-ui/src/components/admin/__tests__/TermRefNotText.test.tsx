// Copyright (c) 2026 Kenneth Stott
// Canary: 142e524d-8bd6-4f40-bb01-8e5272a01e84
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2145, REQ-2282 (amended 2026-12-21, NATURAL_LANGUAGE FLOWS FROM A TERM TO ITS TEXT
// COLUMNS): natural_language on a term reaches only its text columns; the term's detail lists the
// others as linked but not text.

import { describe, expect, it, vi } from "vitest";
import { render, screen } from "../../../test-utils/render";
import type { GlossaryRef, GlossaryTermDetail } from "../../../api/glossary";

vi.mock("../../graph3d/OntologyGraph", () => ({
  OntologySnippet: (props: { testId: string }) => <div data-testid={props.testId} />,
}));
vi.mock("../GlossaryGroundedTables", () => ({ GlossaryGroundedTables: () => null }));
vi.mock("../GlossaryRelationships", () => ({ GlossaryRelationships: () => null }));
vi.mock("../../TagControl", () => ({ TagControl: () => null }));
// REQ-2384: the grounded lists' links are drawn for the viewer's rights.
const auth = vi.hoisted(() => ({ capabilities: [] as string[] }));
vi.mock("../../../context/AuthContext", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../context/AuthContext")>()),
  useAuth: () => auth,
}));

import { TermReadView } from "../TermReadView";

const term: GlossaryTermDetail = {
  command_refs: [],
  id: 1,
  name: "Customer",
  definition: "A party that buys.",
  calculation_method: null,
  is_abstract: false,
  deprecated: false,
  ref_count: 0,
  table_count: 0,
  identity_gap: false,
  related_to: 0,
  export_excluded: false,
  retired: false,
  grounding: "not_grounded",
  agent_visible: true,
  domains: ["sales"],
  findings: 0,
  status: "draft",
  status_reason: null,
  status_by: null,
  retire_on: null,
  refs: [],
  edges_in: [],
  uncovered: [],
  table_relationships: [],
  edges_rejected: [],
  edges_out: [],
  experts: [],
  tags: [],
  pending_on: [],
  grounding_metrics: [],
  curatable: true,
  measured_by: [],
  iri: null,
  entity: null,
  can_make_entity: false,
  definition_generated: false,
};

const ref = (table_id: number, column_name: string, text: boolean): GlossaryRef => ({
  table_id,
  column_name,
  column_alias: null,
  source_id: "pg",
  schema_name: "public",
  table_name: `t${table_id}`,
  alias: null,
  domain_id: "sales",
  text,
  edge_kind: "ref",
});

const refs = [ref(1, "notes", true), ref(2, "notes_code", false)];

const view = (tags: GlossaryTermDetail["tags"]) => (
  <TermReadView
    term={{ ...term, refs, ref_count: refs.length, tags }}
    relTypeOptions={[]}
    otherTermOptions={[]}
    relLabel={(_o, relType) => relType}
    navigateToTerm={vi.fn()}
    canEdit={false}
    onTagsChanged={vi.fn()}
    onEdgesChanged={vi.fn()}
  />
);

describe("a term tagged natural_language lists its columns that are not text", () => {
  it.each(["natural_language", "natural_language:customer,order"])(
    "marks a linked column that is not text when the term carries %s",
    (tag_id) => {
      render(view([{ tag_id, reason: null }]));
      expect(screen.getByTestId("glossary-ref-not-text-2-notes_code")).toHaveTextContent(
        "Linked, not text",
      );
      expect(screen.queryByTestId("glossary-ref-not-text-1-notes")).toBeNull();
    },
  );

  it("marks no column when the term does not carry natural_language", () => {
    render(view([{ tag_id: "pii", reason: "a home address" }]));
    expect(screen.queryByTestId("glossary-ref-not-text-2-notes_code")).toBeNull();
  });
});

describe("Grounded in columns names each grounding (REQ-2141)", () => {
  it("own for a column of a table the term classes, ref for one of any other", () => {
    const own: GlossaryRef = { ...ref(1, "id", false), edge_kind: "own" };
    render(
      <TermReadView
        term={{ ...term, refs: [own, ref(2, "customer_id", false)], ref_count: 2 }}
        relTypeOptions={[]}
        otherTermOptions={[]}
        relLabel={(_o, relType) => relType}
        navigateToTerm={vi.fn()}
        canEdit={false}
        onTagsChanged={vi.fn()}
        onEdgesChanged={vi.fn()}
      />,
    );
    expect(screen.getByTestId("glossary-grounding-1-id")).toHaveTextContent(/^own$/);
    expect(screen.getByTestId("glossary-grounding-2-customer_id")).toHaveTextContent(/^ref$/);
  });
});

describe("Grounded in columns names a column and its table as SQL serves them", () => {
  it("by the alias where one is set, else the name", () => {
    render(
      <TermReadView
        term={{
          ...term,
          refs: [
            { ...ref(1, "qty", true), column_alias: "quantity", alias: "inventory" },
            ref(2, "status", true),
          ],
          ref_count: 2,
        }}
        relTypeOptions={[]}
        otherTermOptions={[]}
        relLabel={(_o, relType) => relType}
        navigateToTerm={vi.fn()}
        canEdit={false}
        onTagsChanged={vi.fn()}
        onEdgesChanged={vi.fn()}
      />,
    );
    for (const shown of ["quantity", "inventory", "status", "t2"])
      expect(screen.getByText(shown)).toBeInTheDocument();
    for (const registered of ["qty", "t1"]) expect(screen.queryByText(registered)).toBeNull();
  });
});
