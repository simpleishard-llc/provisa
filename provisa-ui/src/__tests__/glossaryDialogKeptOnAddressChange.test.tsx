// Copyright (c) 2026 Kenneth Stott
// Canary: 3f8b2d61-7c4e-4a95-b0d2-9e1a6c5f8b37
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277 (amended 2026-12-16, DIALOGS AND POLLY): a form dialog open on a term's panel keeps what
// was typed. The term open is read when it opens, not again when another part of the address
// changes: reading it again put a loader in the panel's place, which took the open Make an entity
// dialog (and what was typed in it) with it.

import { beforeEach, expect, it, vi } from "vitest";
import { useSearchParams } from "react-router-dom";
import { fireEvent, render, screen, waitFor } from "../test-utils/render";
import { GlossaryTab } from "../components/admin/GlossaryTab";
import type { GlossaryTermDetail, ListedGlossaryTerm } from "../api/glossary";

vi.mock("../components/graph3d/OntologyGraph", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../components/graph3d/OntologyGraph")>()),
  OntologySnippet: () => null,
}));
vi.mock("../api/glossary", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api/glossary")>()),
  listAttributablePeople: vi.fn(async () => []),
  listGlossaryTerms: vi.fn(),
  fetchGlossaryTerm: vi.fn(),
  listTermTables: vi.fn(async () => []),
  fetchGlossaryFindings: vi.fn(async () => []),
}));
vi.mock("../api/entities", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api/entities")>()),
  // The dialog's groundings stay unread: the form is drawn, its fields are not needed here.
  fetchTermGroundings: vi.fn(() => new Promise(() => {})),
}));
vi.mock("../hooks/useAdminQueries", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../hooks/useAdminQueries")>()),
  useTables: () => ({ tables: [], loading: false, error: undefined, refetch: vi.fn() }),
  useRelationships: () => ({
    relationships: [],
    loading: false,
    error: undefined,
    refetch: vi.fn(),
  }),
}));
vi.mock("@mantine/notifications", () => ({ notifications: { show: vi.fn() } }));
vi.mock("../context/AuthContext", () => ({
  useAuth: () => ({
    capabilities: ["glossary_read", "glossary_rw"],
    activeOrgId: "acme",
    actingRoles: "org_admin",
  }),
}));

import { fetchGlossaryTerm, listGlossaryTerms } from "../api/glossary";

const mockList = vi.mocked(listGlossaryTerms);
const mockFetchTerm = vi.mocked(fetchGlossaryTerm);

const PARTY: ListedGlossaryTerm = {
  id: 41,
  name: "party",
  definition: "Someone the business deals with.",
  calculation_method: null,
  is_abstract: false,
  deprecated: false,
  ref_count: 1,
  table_count: 0,
  identity_gap: false,
  related_to: 0,
  grounded_to: null,
  relationships: 0,
  findings: 0,
  status: "approved",
  status_reason: null,
  status_by: null,
  retire_on: null,
  export_excluded: false,
  retired: false,
  grounding: "grounded",
  agent_visible: true,
  domains: ["crm"],
};
const DETAIL: GlossaryTermDetail = {
  ...PARTY,
  refs: [],
  command_refs: [],
  edges_out: [],
  edges_in: [],
  uncovered: [],
  table_relationships: [],
  edges_rejected: [],
  experts: [],
  tags: [],
  pending_on: [],
  grounding_metrics: [],
  curatable: true,
  measured_by: [],
  iri: null,
  entity: null,
  can_make_entity: true,
  definition_generated: false,
};

/** Another part of the page writing its own parameter into the address. */
function OtherParam() {
  const [, setParams] = useSearchParams();
  return (
    <button
      data-testid="other-param"
      onClick={() =>
        setParams((was) => {
          const next = new URLSearchParams(was);
          next.set("other", "1");
          return next;
        })
      }
    />
  );
}

beforeEach(() => {
  window.localStorage.clear();
  HTMLElement.prototype.checkVisibility = () => true;
  mockList.mockReset();
  mockList.mockImplementation(async () => [PARTY]);
  mockFetchTerm.mockReset();
  mockFetchTerm.mockImplementation(async () => DETAIL);
});

it("keeps the Make an entity dialog open when another parameter of the address changes", async () => {
  render(
    <>
      <GlossaryTab />
      <OtherParam />
    </>,
    { initialEntries: ["/context/ontology?term=41"] },
  );
  fireEvent.click(await screen.findByTestId("term-make-entity"));
  expect(await screen.findByTestId("term-entity-form")).toBeInTheDocument();
  const reads = mockFetchTerm.mock.calls.length;

  fireEvent.click(screen.getByTestId("other-param"));
  // Give a read of the term (deferred by a timer) its turn.
  await new Promise((resolve) => setTimeout(resolve, 50));

  await waitFor(() => expect(screen.getByTestId("term-entity-form")).toBeInTheDocument());
  expect(mockFetchTerm.mock.calls.length).toBe(reads);
});
