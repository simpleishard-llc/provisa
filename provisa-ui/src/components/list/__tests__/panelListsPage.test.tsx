// Copyright (c) 2026 Kenneth Stott
// Canary: 3e8faf62-f3fe-45f2-bd20-724609971f97
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2367 (amended 2026-12-24, A LIST INSIDE A PANEL OR DIALOG PAGES TOO): the lists inside panels,
// dialogs and settings sections each draw one page of 50 rows out of 1,000, and what is typed,
// ticked or added is by the row's place among all of them. A table's own column lists:
// pages/tables/__tests__/columnListsPage.test.tsx.

import { useState } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
vi.mock("../../../context/AuthContext", () => ({
  useAuth: () => ({ capabilities: ["user_management", "glossary_read"] }),
}));
// One Set for every render, as the provider hands out.
const domains = vi.hoisted(() => ({ checkedDomains: new Set<string>() }));
vi.mock("../../../context/DomainFilterContext", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../context/DomainFilterContext")>()),
  useDomainFilter: () => domains,
}));
vi.mock("../../TagControl", () => ({ TagControl: () => null }));
vi.mock("../../../pages/tables/TableAccessPanel", () => ({ TableAccessPanel: () => null }));
const api = vi.hoisted(() => ({
  fetchRoleEffective: vi.fn(),
  fetchBids: vi.fn(),
  declineBid: vi.fn(),
  fetchOrgSuspensions: vi.fn(),
  discoverSourceSchema: vi.fn(),
  fetchScannableDocuments: vi.fn(),
  fetchScans: vi.fn(),
  fetchLibraryDocument: vi.fn(),
  fetchCitedBy: vi.fn(),
  fetchAiModels: vi.fn(),
  setAiModels: vi.fn(),
  previewTermEdges: vi.fn(),
  acceptTermEdges: vi.fn(),
}));
vi.mock("../../../api/roleRights", () => ({ fetchRoleEffective: api.fetchRoleEffective }));
vi.mock("../../../api/dataProductOffers", () => ({
  fetchBids: api.fetchBids,
  acceptBid: vi.fn(),
  declineBid: api.declineBid,
}));
vi.mock("../../../api/admin", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../api/admin")>()),
  fetchOrgSuspensions: api.fetchOrgSuspensions,
  discoverSourceSchema: api.discoverSourceSchema,
  fetchIrTypes: () => Promise.resolve(["text", "integer"]),
}));
vi.mock("../../../hooks/useAdminQueries", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../hooks/useAdminQueries")>()),
  useRoles: () => ({ roles: [{ id: "analyst" }] }),
  useTables: () => ({ tables: [], loading: false, refetch: vi.fn() }),
}));
vi.mock("../../../api/termFinding", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../api/termFinding")>()),
  fetchScannableDocuments: api.fetchScannableDocuments,
  fetchScans: api.fetchScans,
}));
vi.mock("../../../api/referenceLibrary", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../api/referenceLibrary")>()),
  fetchLibraryDocument: api.fetchLibraryDocument,
  fetchCitedBy: api.fetchCitedBy,
}));
vi.mock("../../../api/aiModels", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../api/aiModels")>()),
  fetchAiModels: api.fetchAiModels,
  fetchVendorModels: () => Promise.resolve([]),
  fetchModelLimits: () => new Promise(() => undefined),
  setAiModels: api.setAiModels,
}));
vi.mock("../../../api/termEdgeSets", () => ({
  previewTermEdges: api.previewTermEdges,
  acceptTermEdges: api.acceptTermEdges,
  undoTermEdgeSet: vi.fn(),
  fetchLatestTermEdgeSet: () => Promise.resolve({ change_set: null }),
}));

import { fireEvent, render, screen, waitFor, within } from "../../../test-utils/render";
import i18n from "../../../i18n";
import { AiModelsTab } from "../../admin/AiModelsTab";
import { GlossaryRelationships } from "../../admin/GlossaryRelationships";
import { SuspendedAccess } from "../../admin/SuspendedAccess";
import { SchemaDiscovery } from "../../SchemaDiscovery";
import { BulkAcceptTermEdges } from "../../../pages/context/BulkAcceptTermEdges";
import { RequestsTab } from "../../../pages/data-products/tabs/RequestsTab";
import { LibraryDetail } from "../../../pages/library/LibraryDetail";
import { RoleDataAccess } from "../../../pages/security/RoleDataAccess";
import { SourceTablesList } from "../../../pages/sources/SourceTablesList";
import { FindTermsHarness } from "../../../test-utils/findTermsDialog";
import type { GlossaryTermDetail } from "../../../api/glossary";
import type { LibraryDocument } from "../../../api/referenceLibrary";
import type { TableRow } from "../../../types/admin";
import { FormLayout } from "../../form/FormLayout";
import { NEW_DEFINITION } from "../../../pages/tables/definedTables";
import type { ColumnForm } from "../../../pages/tables/types";

const PAGE = 50;
const many = <T,>(make: (i: number) => T, n = 1000): T[] =>
  Array.from({ length: n }, (_, i) => make(i));
const drawn = (pattern: RegExp) =>
  [...document.querySelectorAll("[data-testid]")].filter((e) =>
    pattern.test(e.getAttribute("data-testid")!),
  ).length;
/** The controls with an accessible name, by its attribute: a role query over a page of 50 rows of
 *  fields computes every one's name. */
const labelled = (name: string) => [
  ...document.querySelectorAll<HTMLInputElement>(`[aria-label="${name}"]`),
];
const toPage = (pager: string, n: number) =>
  fireEvent.click(within(screen.getByTestId(pager)).getByRole("button", { name: String(n) }));

beforeEach(() => {
  window.localStorage.clear();
  for (const f of Object.values(api)) f.mockReset();
});

describe("a source's tables", () => {
  const tables = (n: number, sourceId = "pg") =>
    many(
      (i) => ({ id: i, sourceId, tableName: `t${i}`, domainId: "sales" }),
      n,
    ) as unknown as TableRow[];

  it("draw 50 of 1,000, and no pager at 50", () => {
    const { rerender } = render(<SourceTablesList sourceId="pg" tables={tables(1000)} />);
    expect(drawn(/^source-table-\d+$/)).toBe(PAGE);
    toPage("source-tables-pager", 3);
    expect(screen.getByTestId("source-table-100")).toBeInTheDocument();
    // Another source's tables open on their first page.
    rerender(<SourceTablesList sourceId="lake" tables={tables(1000, "lake")} />);
    expect(screen.getByTestId("source-table-0")).toBeInTheDocument();
    rerender(<SourceTablesList sourceId="pg" tables={tables(50)} />);
    expect(drawn(/^source-table-\d+$/)).toBe(PAGE);
    expect(screen.queryByTestId("source-tables-pager")).toBeNull();
  });
});

describe("a role's data access", () => {
  it("draws 50 of 1,000 tables, and 50 of a table's 1,000 columns", async () => {
    const column = (i: number) => ({
      name: `c${i}`,
      scope: "domain",
      read: true,
      write: [],
      mask: null,
      row_rule: null,
      granted_by: null,
      via: [],
      reach: "domain",
    });
    api.fetchRoleEffective.mockResolvedValue({
      data: many((i) => ({
        table_id: i,
        domain: "sales",
        name: `sales.t${i}`,
        reach: "domain",
        columns: many(column, i === 0 ? 1000 : 1),
      })),
    });
    render(<RoleDataAccess roleId="analyst" />);
    await screen.findByTestId("role-data-table-0");
    expect(drawn(/^role-data-table-\d+$/)).toBe(PAGE);
    expect(drawn(/^role-data-column-0-/)).toBe(PAGE);
    toPage("role-data-columns-0-pager", 2);
    expect(screen.getByTestId("role-data-column-0-c50")).toBeInTheDocument();
    toPage("role-data-pager", 2);
    expect(screen.getByTestId("role-data-table-50")).toBeInTheDocument();
  });
});

describe("a term's relationships", () => {
  const edge = (i: number) => ({
    term_id: i + 2,
    rel_type: "PART_OF" as const,
    status: "confirmed",
    name: `term ${i}`,
    domains: [],
  });
  function Terms({ refusedEdge }: { refusedEdge?: { edge: string } }) {
    const [out, setOut] = useState(() => many(edge, 600));
    const [termId, setTermId] = useState<string | null>("5000");
    return (
      <GlossaryRelationships
        detail={
          {
            id: 1,
            name: "order",
            domains: [],
            edges_out: out,
            edges_in: many((i) => edge(i + 1000), 300),
            uncovered: many(
              (i) => ({ term_id: 9000 + i, name: `u${i}`, count: 1, relationships: [] }),
              100,
            ),
            table_relationships: [],
            edges_rejected: many((i) => ({ ...edge(i + 3000), direction: "out" })),
          } as unknown as GlossaryTermDetail
        }
        canEdit
        relEditMode
        relTypeOptions={[{ value: "PART_OF", label: "Part of" }]}
        otherTermOptions={[]}
        edgeTermId={termId}
        setEdgeTermId={setTermId}
        edgeRelType="PART_OF"
        setEdgeRelType={() => undefined}
        edgeFlipped={false}
        setEdgeFlipped={() => undefined}
        navigateToTerm={vi.fn()}
        act={async (fn) => fn()}
        relLabel={(_o, rel) => rel}
        t={i18n.getFixedT("en")}
        retypeGlossaryEdge={vi.fn()}
        removeGlossaryEdge={vi.fn()}
        addGlossaryEdge={async (_from, to) =>
          setOut((held) => [...held, { ...edge(0), term_id: to, name: "added" }])
        }
        refusedEdge={refusedEdge}
      />
    );
  }
  const row = /^glossary-(edge-(out|in)-\d+-PART_OF|uncovered-\d+)$/;

  it("draw 50 of 1,000 of every kind together, and 50 of the rejected", () => {
    render(<Terms />);
    expect(drawn(row)).toBe(PAGE);
    expect(drawn(/^glossary-edge-rejected-/)).toBe(PAGE);
    toPage("glossary-relationships-pager", 20);
    expect(drawn(row)).toBe(PAGE);
    expect(screen.getByTestId("glossary-uncovered-9099")).toBeInTheDocument();
    toPage("glossary-relationships-pager", 19);
    expect(screen.getByTestId("glossary-uncovered-9000")).toBeInTheDocument();
  });

  it("open the page of one just added, and of the one Save was refused over", async () => {
    const { rerender } = render(<Terms />);
    fireEvent.click(screen.getByTestId("glossary-edge-add-btn"));
    expect(await screen.findByTestId("glossary-edge-out-5000-PART_OF")).toBeInTheDocument();
    rerender(<Terms refusedEdge={{ edge: "1>302:PART_OF" }} />);
    expect(screen.getByTestId("glossary-edge-out-302-PART_OF")).toBeInTheDocument();
    rerender(<Terms refusedEdge={{ edge: "1002>1:PART_OF" }} />);
    expect(screen.getByTestId("glossary-edge-in-1002-PART_OF")).toBeInTheDocument();
  });
});

describe("the scans of Find terms", () => {
  it("draw 50 of 1,000", async () => {
    api.fetchScannableDocuments.mockResolvedValue([]);
    api.fetchScans.mockResolvedValue(
      many((i) => ({
        id: i,
        document_id: i,
        document_title: `Doc ${i}`,
        document_source: null,
        domains: [],
        status: "done",
        started_at: "2026-10-29T09:00:00Z",
        counts: {},
      })),
    );
    render(
      <FindTermsHarness
        terms={[]}
        domainOptions={[]}
        domainsEnabled={false}
        defaultDomains={[]}
        onClose={() => undefined}
        onGlossaryChanged={() => undefined}
      />,
    );
    await screen.findByTestId("find-terms-scan-0");
    expect(drawn(/^find-terms-scan-\d+$/)).toBe(PAGE);
    toPage("find-terms-scans-pager", 2);
    expect(screen.getByTestId("find-terms-scan-50")).toBeInTheDocument();
  });
});

describe("the term edges a bulk accept previews", () => {
  it("draw 50 of 1,000; the accept is of what is ticked on every page", async () => {
    const mapping = (i: number) => ({
      from_term_id: i,
      from_name: `T${i}`,
      to_term_id: 9999,
      to_name: "Customer",
      rel_type: "RELATED_TO",
      relationships: ["r"],
      refused: null,
    });
    api.previewTermEdges.mockResolvedValue({ mappings: many(mapping), without_suggestion: [] });
    api.acceptTermEdges.mockResolvedValue({});
    const listed = ["r"];
    render(<BulkAcceptTermEdges relationships={listed} onChanged={() => undefined} />);
    fireEvent.click(screen.getByTestId("health-bulk-accept-open"));
    await screen.findByTestId("health-bulk-accept-mapping-0-RELATED_TO-9999");
    expect(drawn(/^health-bulk-accept-mapping-/)).toBe(PAGE);
    toPage("health-bulk-accept-mappings-pager", 2);
    fireEvent.click(screen.getByTestId("health-bulk-accept-choose-60-RELATED_TO-9999"));
    toPage("health-bulk-accept-mappings-pager", 1);
    expect(screen.getByTestId("health-bulk-accept-accept")).toHaveTextContent("999");
    toPage("health-bulk-accept-mappings-pager", 2);
    expect(screen.getByTestId("health-bulk-accept-choose-60-RELATED_TO-9999")).not.toBeChecked();
    fireEvent.click(screen.getByTestId("health-bulk-accept-accept"));
    await waitFor(() => expect(api.acceptTermEdges).toHaveBeenCalled());
    expect(api.acceptTermEdges.mock.calls[0][0]).toHaveLength(999);
  });
});

describe("a product's bids and datasets", () => {
  it("draw 50 of 1,000, and a decline reason typed is kept while another page is shown", async () => {
    api.fetchBids.mockResolvedValue(
      many((i) => ({
        id: i,
        kind: "bid",
        terms: {},
        requester: "ada",
        purpose: "",
        reason: null,
        status: "pending",
        created_at: "2026-11-11T09:00:00Z",
      })),
    );
    render(<RequestsTab productId="p" datasets={many((i) => ({ id: i, name: `d${i}` }))} />);
    await screen.findByTestId("bid-0");
    expect(drawn(/^bid-\d+$/)).toBe(PAGE);
    expect(drawn(/^data-product-holders-\d+-toggle$/)).toBe(PAGE);
    fireEvent.click(screen.getByTestId("bid-1-decline"));
    const typed = () => {
      const at = screen.getByTestId("bid-1-decline-reason");
      return at.matches("textarea, input") ? at : at.querySelector("textarea, input")!;
    };
    fireEvent.change(typed(), { target: { value: "no purpose" } });
    toPage("data-product-bids-pager", 2);
    expect(screen.queryByTestId("bid-1-decline-form")).toBeNull();
    toPage("data-product-bids-pager", 1);
    expect(typed()).toHaveValue("no purpose");
  });
});

describe("suspended access", () => {
  it("draws 50 of 1,000 tokens and people together", async () => {
    api.fetchOrgSuspensions.mockResolvedValue({
      tokens: many(
        (i) => ({ token_hash: `h${i}`, prefix: `p${i}`, name: "ci", user_id: "a" }),
        475,
      ),
      principals: many((i) => ({ user_id: `u${i}` }), 525),
      events: [],
    });
    render(<SuspendedAccess orgId="acme" onError={vi.fn()} />);
    await screen.findByTestId("suspended-token-p0");
    const row = /^suspended-(token|principal)-/;
    expect(drawn(row)).toBe(PAGE);
    toPage("suspended-access-pager", 20);
    toPage("suspended-access-pager", 19);
    expect(drawn(row)).toBe(PAGE);
    expect(screen.getByTestId("suspended-principal-u425")).toBeInTheDocument();
  });
});

describe("a defined table's columns", () => {
  /** The section as Register tables holds it: the columns are the form's. */
  function Harness({ held }: { held: (columns: ColumnForm[]) => void }) {
    const [columns, setColumns] = useState<ColumnForm[]>([]);
    const [definition, setDefinition] = useState(NEW_DEFINITION);
    held(columns);
    return (
      <FormLayout>
        <SchemaDiscovery
          sourceId="m"
          sourceType="mongodb"
          definition={definition}
          setDefinition={setDefinition}
          required={() => ({ required: true, error: undefined, onBlur: () => {}, ref: () => {} })}
          columns={columns}
          setColumns={setColumns}
          roleIds={["analyst"]}
          irTypes={["text", "integer"]}
        />
      </FormLayout>
    );
  }
  async function discover() {
    api.discoverSourceSchema.mockResolvedValue({
      columns: many((i) => ({ name: `c${i}`, type: "text", description: "", source_path: "" })),
    });
    const held = vi.fn();
    render(<Harness held={held} />);
    fireEvent.click(screen.getByTestId("discover-schema-btn"));
    await screen.findByTestId("discover-col-pk-c0");
    return () => held.mock.lastCall![0] as ColumnForm[];
  }
  const rows = () => drawn(/^discover-col-pk-/);

  it("draw 50 of 1,000, and select all is of every column and says so", async () => {
    await discover();
    expect(rows()).toBe(PAGE);
    expect(screen.getByTestId("discover-selected-count")).toHaveTextContent(
      "1000 of 1000 columns selected, across every page",
    );
    fireEvent.click(labelled("Select all columns")[0]);
    expect(screen.getByTestId("discover-selected-count")).toHaveTextContent("0 of 1000");
    toPage("schema-discovery-pager", 20);
    expect(labelled("Select column c999")[0]).not.toBeChecked();
    fireEvent.click(labelled("Select all columns")[0]);
    expect(labelled("Select column c999")[0]).toBeChecked();
  });

  it("edit and remove the column shown, and open one added", async () => {
    const held = await discover();
    toPage("schema-discovery-pager", 2);
    fireEvent.click(screen.getByTestId("discover-col-pk-c53"));
    toPage("schema-discovery-pager", 1);
    expect(screen.getByTestId("discover-col-pk-c3")).not.toBeChecked();
    toPage("schema-discovery-pager", 2);
    expect(screen.getByTestId("discover-col-pk-c53")).toBeChecked();
    fireEvent.click(labelled("Remove column c54")[0]);
    expect(screen.queryByTestId("discover-col-pk-c54")).toBeNull();
    toPage("schema-discovery-pager", 1);
    fireEvent.click(screen.getByTestId("add-column-btn"));
    expect(screen.getByTestId("discover-col-pk-999")).toBeInTheDocument();
    // What the form registers is every column, not the page's.
    expect(held()).toHaveLength(1000);
    expect(
      held()
        .filter((c) => c.isPrimaryKey)
        .map((c) => c.name),
    ).toEqual(["c53"]);
  });
});

describe("AI models", () => {
  it("draw 50 of 1,000 vector models and endpoints; an edit is kept and one added is opened", async () => {
    api.fetchAiModels.mockResolvedValue({
      ai_models: {
        table_description: "",
        column_description: "",
        relationship_inference: "",
        sql_generation: "",
        table_selection: "",
        mcp_chat: "",
        glossary_term_finding: "",
        library_pdf_structure: "",
      },
      vector_models: many((i) => ({
        id: `v${i}`,
        provider: "openai",
        dimensions: 1,
        api_key_env: null,
        base_url: null,
        enabled: true,
        version: null,
        batch_texts: null,
        batch_tokens: null,
        concurrent_requests: 1,
        price_per_million_tokens: null,
      })),
      ai_endpoints: many((i) => ({
        id: `e${i}`,
        style: "openai",
        base_url: "",
        api_key_env: null,
        enabled: true,
      })),
      model_limits: {},
      api_keys_set: {},
      nl: { rate_limit: null },
      library: {},
    });
    render(<AiModelsTab />);
    await screen.findByTestId("ai-models-vector-table");
    const ids = () => labelled("Model ID");
    expect(ids()).toHaveLength(PAGE);
    expect(drawn(/^ai-models-endpoint-\d+-id$/)).toBe(PAGE);
    toPage("ai-models-vector-pager", 2);
    fireEvent.change(ids()[3], { target: { value: "renamed" } });
    toPage("ai-models-vector-pager", 1);
    expect(ids()[3]).toHaveValue("v3");
    toPage("ai-models-vector-pager", 2);
    expect(ids()[3]).toHaveValue("renamed");
    fireEvent.click(screen.getByTestId("ai-models-add-endpoint"));
    expect(screen.getByTestId("ai-models-endpoint-1000-id")).toHaveValue("");
    fireEvent.click(screen.getByTestId("ai-models-add-vector"));
    expect(ids()).toHaveLength(1);
  });
});

describe("a library document", () => {
  const doc = {
    id: 4,
    title: "Policy",
    index_status: "ready",
    status: "kept",
    source_kind: "url",
    source: "https://policies.example.com/a.html",
    domains: [],
  } as unknown as LibraryDocument;
  const shown = (tab: string) => (
    <LibraryDetail
      doc={doc}
      canEdit={false}
      tab={tab}
      onTab={vi.fn()}
      onChanged={vi.fn()}
      onRemoved={vi.fn()}
    />
  );
  beforeEach(() => {
    api.fetchLibraryDocument.mockResolvedValue({
      ...doc,
      passage_list: many((i) => ({
        ordinal: i,
        heading_path: `S${i}`,
        section: `S${i}`,
        page: null,
        text: `text ${i}`,
        continues: false,
      })),
      markdown: null,
      editable: false,
      read_only_reason: null,
      reading: null,
    });
    const place = {
      heading_path: null,
      section_heading: null,
      section_page: null,
      state: "current",
      needs_review: false,
    };
    api.fetchCitedBy.mockResolvedValue({
      drifted: 0,
      terms: many((i) => ({
        ...place,
        term_id: i,
        term: `t${i}`,
        ordinal: i,
        quote: "q",
        page: null,
      })),
      tags: many((i) => ({ ...place, tag_id: `d${i}` }), 475),
      tag_assignments: many(
        (i) => ({
          ...place,
          tag_id: `a${i}`,
          object_type: "table",
          object_key: `${i}`,
          object_name: "o",
          rls_rule: null,
        }),
        525,
      ),
    });
  });

  it("draws 50 of 1,000 passages", async () => {
    render(shown("sections"));
    await screen.findByText("text 0");
    expect(document.querySelectorAll(".reflib-passage")).toHaveLength(PAGE);
    toPage("reflib-passages-pager", 2);
    expect(screen.getByText("text 50")).toBeInTheDocument();
  });

  it("draws 50 of 1,000 citing terms and of 1,000 citing tags", async () => {
    render(shown("cited"));
    await screen.findByTestId("reflib-cite-0");
    expect(drawn(/^reflib-cite-\d+$/)).toBe(PAGE);
    expect(drawn(/^reflib-cite-(tag|assignment)-/)).toBe(PAGE);
    toPage("reflib-cited-by-tags-pager", 20);
    expect(screen.getByTestId("reflib-cite-assignment-a524-524")).toBeInTheDocument();
  });
});
