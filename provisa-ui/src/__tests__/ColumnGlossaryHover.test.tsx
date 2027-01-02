// Copyright (c) 2026 Kenneth Stott
// Canary: 8d3f0a27-6b9c-4e15-a2d4-1f7e5c8b9a06
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1387: glossary hover popup on Tables-surface column names.

import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, fireEvent, waitFor } from "../test-utils/render";
import i18n from "../i18n";
import { ColumnGlossaryHover } from "../pages/tables/ColumnGlossaryHover";
import { clearColumnGlossaryCache } from "../pages/tables/columnGlossaryCache";
import type { GlossaryTermDetail } from "../api/glossary";

const t = i18n.getFixedT("en");

vi.mock("../api/glossary", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api/glossary")>()),
  fetchGlossaryTermByRef: vi.fn(),
  fetchGlossaryTermByQueryName: vi.fn(),
}));

import { fetchGlossaryTermByQueryName, fetchGlossaryTermByRef } from "../api/glossary";
import { ColumnsTable } from "../pages/tables/ColumnsTable";
import { blankColumn } from "../pages/tables/types";

const mockFetchByRef = vi.mocked(fetchGlossaryTermByRef);
const mockFetchByQueryName = vi.mocked(fetchGlossaryTermByQueryName);

const REVENUE_DETAIL: GlossaryTermDetail = {
  command_refs: [],
  id: 1,
  name: "Revenue",
  definition: "Money in.",
  calculation_method: null,
  is_abstract: false,
  deprecated: false,
  export_excluded: false,
  retired: false,
  grounding: "grounded",
  agent_visible: true,
  domains: [],
  ref_count: 1,
  table_count: 0,
  identity_gap: false,
  related_to: 0,
  findings: 0,
  status: "approved",
  status_reason: null,
  status_by: null,
  retire_on: null,
  refs: [
    {
      table_id: 10,
      column_name: "amount",
      column_alias: null,
      source_id: "pet-store-pg",
      schema_name: "public",
      table_name: "orders",
      alias: null,
      domain_id: "pet-store",
      edge_kind: "own",
      text: true,
    },
  ],
  edges_out: [{ term_id: 2, rel_type: "KIND_OF", name: "Income", domains: [] }],
  edges_in: [],
  uncovered: [],
  table_relationships: [],
  edges_rejected: [],
  experts: [{ user_id: "alice", kind: "expert" }],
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

function renderHover(tableId: number, columnName: string) {
  return render(
    <ColumnGlossaryHover tableId={tableId} columnName={columnName}>
      <code>{columnName}</code>
    </ColumnGlossaryHover>,
  );
}

describe("ColumnGlossaryHover (REQ-1387)", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    clearColumnGlossaryCache();
  });

  it("hover shows term name, definition, refs, experts, and related terms", async () => {
    mockFetchByRef.mockResolvedValue(REVENUE_DETAIL);
    renderHover(10, "amount");

    fireEvent.mouseEnter(screen.getByText("amount"));

    expect(await screen.findByText("Revenue")).toBeInTheDocument();
    expect(screen.getByText("Money in.")).toBeInTheDocument();
    expect(screen.getByText(/orders\.amount \(own\)/)).toBeInTheDocument();
    expect(screen.getByText(/alice/)).toBeInTheDocument();
    expect(screen.getByText(`${t("glossaryTab.rel_KIND_OF")}: Income`)).toBeInTheDocument();
    expect(mockFetchByRef).toHaveBeenCalledWith(10, "amount");
  });

  it("shows the muted no-definition line and deprecated badge", async () => {
    mockFetchByRef.mockResolvedValue({
      ...REVENUE_DETAIL,
      definition: null,
      deprecated: true,
      experts: [],
      tags: [],
      pending_on: [],
      grounding_metrics: [],
      edges_out: [],
    });
    renderHover(11, "legacy_col");

    fireEvent.mouseEnter(screen.getByText("legacy_col"));

    expect(await screen.findByText(t("glossaryTab.hoverNoDefinition"))).toBeInTheDocument();
    expect(screen.getByText(t("glossaryTab.deprecated"))).toBeInTheDocument();
  });

  it("renders no popup when the column has no term (404 → null)", async () => {
    mockFetchByRef.mockResolvedValue(null);
    renderHover(12, "untermed");

    fireEvent.mouseEnter(screen.getByText("untermed"));

    await waitFor(() => expect(mockFetchByRef).toHaveBeenCalledTimes(1));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(screen.queryByText(t("glossaryTab.hoverNoDefinition"))).not.toBeInTheDocument();
  });

  it("second hover serves from cache without refetching", async () => {
    mockFetchByRef.mockResolvedValue(REVENUE_DETAIL);
    renderHover(13, "amount");
    const target = screen.getByText("amount");

    fireEvent.mouseEnter(target);
    expect(await screen.findByText("Revenue")).toBeInTheDocument();

    fireEvent.mouseLeave(target);
    await waitFor(() => expect(screen.queryByText("Revenue")).not.toBeInTheDocument());

    fireEvent.mouseEnter(target);
    expect(await screen.findByText("Revenue")).toBeInTheDocument();
    expect(mockFetchByRef).toHaveBeenCalledTimes(1);
  });

  it("caches the 404 miss — second hover does not refetch", async () => {
    mockFetchByRef.mockResolvedValue(null);
    renderHover(14, "untermed");
    const target = screen.getByText("untermed");

    fireEvent.mouseEnter(target);
    await waitFor(() => expect(mockFetchByRef).toHaveBeenCalledTimes(1));

    fireEvent.mouseLeave(target);
    fireEvent.mouseEnter(target);
    expect(mockFetchByRef).toHaveBeenCalledTimes(1);
    expect(screen.queryByText(t("glossaryTab.hoverNoDefinition"))).not.toBeInTheDocument();
  });

  // REQ-2158 (amended 2026-11-25): a consumer view names a column by its SQL alias; the glossary
  // is keyed on the physical column, so the hover asks by the query name and the server resolves it.
  it("a consumer view's hover finds an aliased column's term by its query name", async () => {
    mockFetchByQueryName.mockResolvedValue(REVENUE_DETAIL);
    const consumerColumn = blankColumn("revenue", "integer", []);
    render(
      <ColumnsTable
        readOnly
        columns={[consumerColumn]}
        roles={[]}
        irTypes={[]}
        sourceType=""
        tableId={20}
        testId="consumer"
      />,
    );

    fireEvent.mouseEnter(screen.getByText("revenue"));

    expect(await screen.findByText("Revenue")).toBeInTheDocument();
    expect(mockFetchByQueryName).toHaveBeenCalledWith(20, "revenue");
    expect(mockFetchByRef).not.toHaveBeenCalled();
  });

  it("a query name is cached apart from the same physical name", async () => {
    mockFetchByRef.mockResolvedValue(null);
    mockFetchByQueryName.mockResolvedValue(REVENUE_DETAIL);
    render(
      <>
        <ColumnGlossaryHover tableId={21} columnName="customer">
          <code>physical</code>
        </ColumnGlossaryHover>
        <ColumnGlossaryHover tableId={21} columnName="customer" queried>
          <code>queried</code>
        </ColumnGlossaryHover>
      </>,
    );

    fireEvent.mouseEnter(screen.getByText("physical"));
    await waitFor(() => expect(mockFetchByRef).toHaveBeenCalledWith(21, "customer"));
    fireEvent.mouseEnter(screen.getByText("queried"));

    expect(await screen.findByText("Revenue")).toBeInTheDocument();
    expect(mockFetchByQueryName).toHaveBeenCalledWith(21, "customer");
  });
});
