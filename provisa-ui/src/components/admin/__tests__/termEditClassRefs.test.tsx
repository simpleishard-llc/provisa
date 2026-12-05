// Copyright (c) 2026 Kenneth Stott
// Canary: 5d0c7e2a-9b41-4f6e-8a3d-c21f7b9e6d48
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// Issue #383 (REQ-2141, KEYS ON THE CLASS): a Class keeps its tables' keys, the foreign keys
// referring to them and its names. Whether a ref is one of those is the server's rule, read from
// each ref (held_as_class); the term editor offers a table grounding by it and keeps no copy.

import { describe, expect, it, vi } from "vitest";
import { render, screen, waitFor } from "../../../test-utils/render";
import i18n from "../../../i18n";
import type { GlossaryRef, GlossaryTermDetail } from "../../../api/glossary";

vi.mock("../../../api/glossary", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../api/glossary")>()),
  listTermTables: vi.fn(async () => []),
}));
vi.mock("../claimColumns", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../claimColumns")>()),
  columnTerms: vi.fn(async () => new Map()),
}));
// The page's tables know no key of the assignment tables: whether a ref is a Class's is not read
// from them.
vi.mock("../../../hooks/useAdminQueries", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../hooks/useAdminQueries")>()),
  useTables: () => ({ tables: [], loading: false, error: undefined, refetch: vi.fn() }),
  useRelationships: () => ({
    relationships: [],
    loading: false,
    error: undefined,
    refetch: vi.fn(),
  }),
}));
vi.mock("../../../hooks/useCommandOutputColumns", () => ({
  useCommandOutputColumns: () => ({ columns: [], error: null }),
}));
vi.mock("../../../lib/viewDomains", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../lib/viewDomains")>()),
  useViewDomains: () => null,
}));
vi.mock("../../../context/AuthContext", () => ({
  useAuth: () => ({
    capabilities: ["glossary_read", "glossary_rw"],
    activeOrgId: "acme",
    actingRoles: "org_admin",
  }),
}));

import { TermEditForm } from "../TermEditForm";

const t = i18n.getFixedT("en");

const ref = (tableId: number, table: string, column: string, held: boolean): GlossaryRef => ({
  table_id: tableId,
  column_name: column,
  source_id: "shelter",
  schema_name: "public",
  table_name: table,
  alias: null,
  domain_id: "shelter",
  held_as_class: held,
});

const term = (name: string, refs: GlossaryRef[]): GlossaryTermDetail => ({
  id: 7,
  name,
  definition: null,
  calculation_method: null,
  is_abstract: false,
  deprecated: false,
  ref_count: refs.length,
  related_to: 0,
  table_count: 0,
  identity_gap: false,
  export_excluded: false,
  retired: false,
  grounding: "grounded",
  agent_visible: false,
  domains: ["shelter"],
  findings: 0,
  status: "draft",
  status_reason: null,
  status_by: null,
  retire_on: null,
  refs,
  command_refs: [],
  edges_out: [],
  edges_in: [],
  uncovered: [],
  tags: [],
  pending_on: [],
  curatable: true,
  iri: null,
  entity: null,
  can_make_entity: false,
  edges_rejected: [],
  experts: [],
});

const renderForm = (detail: GlossaryTermDetail) =>
  render(
    <TermEditForm
      term={detail}
      otherTermOptions={[]}
      relTypeOptions={[]}
      kindOptions={[]}
      memberOptions={[]}
      domainOptions={[]}
      domainsEnabled={false}
      relLabel={() => ""}
      navigateToTerm={vi.fn()}
      onSaved={vi.fn(async () => undefined)}
      onCancel={vi.fn()}
      onTermCreated={vi.fn()}
    />,
  );

describe("the term editor's Grounded in tables", () => {
  it("is offered to a term holding only refs a Class may keep", async () => {
    renderForm(
      term("assignment", [
        ref(13, "assignments", "id", true),
        ref(14, "assignments_by_breed", "id", true),
        ref(15, "assignments_by_employee", "id", true),
      ]),
    );
    await waitFor(() =>
      expect(screen.getByTestId("glossary-grounded-tables-select")).toBeEnabled(),
    );
    expect(screen.queryByText(t("glossaryTab.groundDisabled"))).toBeNull();
  });

  it("is kept from a Property: a term holding a ref a Class may not keep", async () => {
    renderForm(
      term("note", [ref(13, "assignments", "id", true), ref(16, "notes", "note", false)]),
    );
    expect(await screen.findByTestId("glossary-grounded-tables-select")).toBeDisabled();
    expect(screen.getByText(t("glossaryTab.groundDisabled"))).toBeInTheDocument();
  });
});
