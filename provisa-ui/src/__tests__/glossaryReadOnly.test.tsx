// Copyright (c) 2026 Kenneth Stott
// Canary: 7f1c2d8a-63b4-4d1e-9a07-5c4e08b2f931
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1590: what a holder of `glossary_read` alone is shown. An analyst comes to the glossary to
// find out what a column means, so the whole surface still renders — terms, definitions, refs,
// relationships, experts. Every control that writes is WITHHELD rather than disabled: the endpoint
// behind it answers 403, and a greyed-out button says nothing about why it is greyed out. The
// curator's view of the same tab is GlossaryTab.test.tsx.

import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, fireEvent, within } from "../test-utils/render";
import i18n from "../i18n";
import { GlossaryTab } from "../components/admin/GlossaryTab";
import type { GlossaryTermDetail, ListedGlossaryTerm } from "../api/glossary";

const t = i18n.getFixedT("en");

// jsdom draws no canvas: the term page's ontology snippet is tested on its own (TermDag.test.tsx).
vi.mock("../components/graph3d/OntologyGraph", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../components/graph3d/OntologyGraph")>()),
  OntologySnippet: () => null,
}));
vi.mock("../api/glossary", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api/glossary")>()),
  listGlossaryTerms: vi.fn(),
  fetchGlossaryTerm: vi.fn(),
  // A term with no findings: the findings list names none.
  fetchGlossaryFindings: vi.fn(async () => []),
  listTermTables: vi.fn(async () => []),
  listClassTables: vi.fn(async () => []),
}));

vi.mock("../components/admin/claimColumns", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../components/admin/claimColumns")>()),
  columnTerms: vi.fn(async () => new Map()),
}));

vi.mock("@mantine/notifications", () => ({ notifications: { show: vi.fn() } }));

// The right under test. Mutating it per-case is what makes "withheld from a reader, present for a
// curator" a single assertion pair rather than two suites that could drift apart.
const auth = { capabilities: ["glossary_read"] as string[], actingRoles: "analyst" };
vi.mock("../context/AuthContext", () => ({ useAuth: () => auth }));

import { fetchGlossaryTerm, listGlossaryTerms } from "../api/glossary";

const mockList = vi.mocked(listGlossaryTerms);
const mockFetchTerm = vi.mocked(fetchGlossaryTerm);

const REVENUE: ListedGlossaryTerm = {
  id: 1,
  name: "Revenue",
  definition: "Money in.",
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
  domains: [],
};
const CHURN: ListedGlossaryTerm = {
  ...REVENUE,
  id: 2,
  name: "Churn",
  definition: null,
  ref_count: 0,
  table_count: 0,
  identity_gap: false,
  related_to: 0,
  findings: 0,
  status: "draft",
  status_reason: null,
  status_by: null,
  retire_on: null,
};

const REVENUE_DETAIL: GlossaryTermDetail = {
  command_refs: [],
  ...REVENUE,
  refs: [
    {
      table_id: 10,
      column_name: "revenue",
      column_alias: null,
      source_id: "erp",
      schema_name: "public",
      table_name: "orders",
      alias: "Orders",
      domain_id: "sales",
      text: true,
      edge_kind: "ref",
    },
  ],
  edges_out: [{ term_id: 2, rel_type: "RELATED_TO", name: "Churn", domains: [] }],
  edges_in: [{ term_id: 2, rel_type: "PART_OF", name: "Churn", domains: [] }],
  uncovered: [],
  table_relationships: [],
  edges_rejected: [],
  experts: [{ user_id: "u1", kind: "expert" }],
  tags: [],
  pending_on: [],
  grounding_metrics: [],
  iri: null,
  entity: null,
  can_make_entity: false,
  definition_generated: false,
  curatable: true,
  measured_by: [],
};

/** Mount the tab and open Revenue. */
async function openRevenue() {
  render(<GlossaryTab />);
  fireEvent.click(await screen.findByTestId("glossary-item-1"));
  // The term's read fields prove the detail arrived — waiting on the panel itself would pass
  // before the fetch resolved and make every absence assertion vacuous.
  await screen.findByTestId("glossary-read-fields");
}

// Every control that reaches a `glossary_rw` endpoint: those of the term read, then those of its
// Edit form.
const READ_CONTROLS = [
  "glossary-new-btn",
  // The AI menu's trigger; its Definitions and Relationships items exist only while it is open.
  "glossary-generate-menu",
  "glossary-edit-btn",
  // The term's toggles in its panel's head.
  "glossary-pii-toggle",
  "glossary-export-excluded-toggle",
  "glossary-retire-btn",
  "glossary-delete-btn",
];
const FORM_CONTROLS = [
  "glossary-name-input",
  "glossary-edit-save",
  "glossary-move-select-10-revenue",
  "glossary-claim-columns",
  "glossary-edge-out-rel-2",
  "glossary-edge-in-rel-2",
  "glossary-edge-rel-select",
  "glossary-edge-term-select",
  "glossary-edge-add-btn",
  "glossary-expert-user-input",
  "glossary-expert-kind-select",
  "glossary-expert-add-btn",
];
const WRITE_CONTROLS = [...READ_CONTROLS, ...FORM_CONTROLS];

describe("glossary read-only mode", () => {
  beforeEach(() => {
    auth.capabilities = ["glossary_read"];
    mockList.mockReset();
    mockFetchTerm.mockReset();
    mockList.mockResolvedValue([REVENUE, CHURN]);
    mockFetchTerm.mockResolvedValue(REVENUE_DETAIL);
  });

  it("withholds every control that writes", async () => {
    await openRevenue();
    for (const testid of WRITE_CONTROLS) {
      expect(screen.queryByTestId(testid), testid).toBeNull();
    }
  });

  it("shows the same controls to a curator", async () => {
    // The other half of the assertion above: withheld because the right is missing, not because
    // the testid moved or the control was deleted outright.
    auth.capabilities = ["glossary_read", "glossary_rw"];
    await openRevenue();
    for (const testid of READ_CONTROLS) {
      expect(screen.queryByTestId(testid), testid).not.toBeNull();
    }
    expect(screen.queryByTestId("glossary-read-only")).toBeNull();
    // The term opens read even for a curator; Edit opens the form with the rest.
    fireEvent.click(screen.getByTestId("glossary-edit-btn"));
    await screen.findByTestId("glossary-edit-form");
    for (const testid of FORM_CONTROLS) {
      expect(screen.queryByTestId(testid), testid).not.toBeNull();
    }
  });

  it("withholds a term's edit, status changes and delete where the server would refuse them", async () => {
    // REQ-1327: glossary_rw is not enough on its own: the term's curation rule (an author's claim,
    // the enterprise scope, the curator's domains) decides, and the detail reports its answer.
    auth.capabilities = ["glossary_read", "glossary_rw"];
    mockFetchTerm.mockResolvedValue({ ...REVENUE_DETAIL, curatable: false });
    await openRevenue();
    for (const testid of [
      "glossary-edit-btn",
      "glossary-pii-toggle",
      "glossary-export-excluded-toggle",
      "glossary-retire-btn",
      "glossary-delete-btn",
    ]) {
      expect(screen.queryByTestId(testid), testid).toBeNull();
    }
    // Duplicating is a create, which glossary_rw alone allows.
    expect(screen.getByTestId("glossary-duplicate-btn")).toBeInTheDocument();
  });

  it("says why the curation controls are absent", async () => {
    await openRevenue();
    expect(screen.getByTestId("glossary-read-only")).toHaveTextContent(t("glossaryTab.readOnly"));
  });

  it("still renders the term, its definition, refs, relationships and experts", async () => {
    await openRevenue();

    expect(screen.getByTestId("glossary-read-fields")).toHaveTextContent("Revenue");
    expect(screen.getByTestId("glossary-detail")).toHaveTextContent("Money in.");
    expect(screen.getByTestId("glossary-ref-10-revenue")).toBeInTheDocument();
    expect(screen.getByTestId("glossary-edge-out-2-RELATED_TO")).toBeInTheDocument();
    expect(screen.getByTestId("glossary-edge-in-2-PART_OF")).toBeInTheDocument();
    expect(screen.getByTestId("glossary-expert-u1")).toBeInTheDocument();
  });

  it("reads a relationship as the sentence the picker would have shown", async () => {
    // The picker is gone, so the type has to be spelled out — an unlabelled "RELATED_TO" would be
    // the one part of the page a reader came for that the read-only view lost.
    await openRevenue();
    const outgoing = screen.getByTestId("glossary-edge-out-2-RELATED_TO");
    expect(within(outgoing).getByText(t("glossaryTab.rel_RELATED_TO"))).toBeInTheDocument();
    const incoming = screen.getByTestId("glossary-edge-in-2-PART_OF");
    expect(within(incoming).getByText(t("glossaryTab.rel_PART_OF"))).toBeInTheDocument();
  });

  it("reads the name as a value, with no control to change it or the export setting", async () => {
    await openRevenue();
    const read = screen.getByTestId("glossary-read-fields");
    expect(read).toHaveTextContent("Revenue");
    expect(screen.queryByTestId("glossary-name-input")).toBeNull();
    expect(screen.queryByTestId("glossary-export-excluded-toggle")).toBeNull();
  });

  it("keeps searching and filtering, which write nothing", async () => {
    await openRevenue();
    expect(screen.getByTestId("glossary-search")).toBeInTheDocument();
    expect(screen.getByTestId("glossary-grounding-filter")).toBeInTheDocument();
  });
});
