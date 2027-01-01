// Copyright (c) 2026 Kenneth Stott
// Canary: 1f6c5ef0-e51e-488f-9bf5-d5e1c789a138
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1375 (amended 2026-12-30): the form shows the tags its save copies to the columns it derives,
// each with its source, and the person may take any off before it is saved.

import { useEffect, useState } from "react";
import { describe, it, expect, vi } from "vitest";
import userEvent from "@testing-library/user-event";
import { render, screen, waitFor } from "../../../test-utils/render";

vi.mock("../../../api/admin", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../api/admin")>()),
}));

import { TableEditForm } from "../TableEditForm";
import { buildTableUpdateInput } from "../helpers";
import type { TableSection } from "../tableSections";
import type { CopiedTag, RegisteredTable, TableColumn } from "../../../types/admin";
import { CopiedTags } from "../../../hooks/admin.graphql";

const asked = vi.fn();
const copies = (tags: CopiedTag[]) => ({
  request: {
    query: CopiedTags,
    variables: (v: Record<string, unknown>) => {
      asked(v);
      return true;
    },
  },
  maxUsageCount: Number.POSITIVE_INFINITY,
  result: { data: { copiedTags: tags.map((t) => ({ __typename: "CopiedTagType", ...t })) } },
});

const CONTACT = {
  id: 1,
  columnName: "contact",
  dataType: "text",
  visibleTo: ["reader"],
  masks: [],
  scope: "domain",
} as unknown as TableColumn;

const PII: CopiedTag = {
  column: "contact",
  tagId: "pii",
  sources: ["crm.public.customers.email"],
  hidden: 0,
};

function makeTable(overrides: Partial<RegisteredTable> = {}): RegisteredTable {
  return {
    id: 1,
    version: 1,
    sourceId: "src",
    domainId: "dom",
    schemaName: "public",
    tableName: "orders_view",
    alias: null,
    sqlSchema: null,
    sqlName: null,
    description: null,
    registeredAt: "2026-11-01T00:00:00+00:00",
    cacheTtl: null,
    roleTtl: [],
    rootFields: { selectByPk: null, selectAggregate: null },
    pagingKind: null,
    pagination: null,
    pagingCeilingRows: null,
    replicate: null,
    region: null,
    withdrawn: false,
    sourceWithdrawn: false,
    loadProtected: null,
    offPeakWindow: null,
    offPeakTz: null,
    refreshPolicySummary: null,
    gqlNamingConvention: null,
    watermarkColumn: null,
    changeSignal: null,
    probeQuery: null,
    probeType: null,
    freshnessCommand: null,
    freshnessUnknown: null,
    columns: [CONTACT],
    implicitMeasures: [],
    implicitDimensions: [],
    derivedTags: [],
    apiEndpoint: null,
    apiEndpointError: null,
    viewSql: "SELECT email AS contact FROM customers",
    dqContract: null,
    materialize: false,
    mvRefreshInterval: 300,
    mvDebounceQuiet: 0,
    mvDebounceMaxDelay: 5,
    pushDebounceQuiet: 0,
    pushDebounceMaxDelay: 5,
    mvConsistency: "shared",
    mvPreprocess: null,
    mvHoldOnFailingChecks: false,
    mdmMapping: false,
    businessKey: [],
    validTime: null,
    recordedTime: null,
    mvPersist: "replace",
    mvPrimaryKey: [],
    mvIncremental: false,
    mvRebuildEvery: null,
    incrementalOption: { available: true, code: null, reason: null },
    mvCalendar: null,
    mvGrain: null,
    mvAllowedLateness: 0,
    mvExpectedEvents: null,
    mvBusinessDayGrain: false,
    productIds: [], // REQ-1634
    enableAggregates: false,
    enableGroupBy: false,
    approvalHook: false,
    canDeployToDb: false,
    writeOps: ["delete", "insert", "update"],
    live: null,
    writeGrants: [],
    uniqueConstraints: [],
    computedColumns: [],
    graphqlFieldName: null,
    timeTravel: null,
    dqDataset: null,
    qualityCheckers: [],
    rowMaterialize: false,
    ...overrides,
  };
}

const seen = vi.fn();
/** The table the form holds now. */
const held = () => seen.mock.lastCall![0] as RegisteredTable;

function Form({ table, section }: { table: RegisteredTable; section: TableSection }) {
  const [editing, setEditing] = useState<RegisteredTable | null>(table);
  const [shown, setShown] = useState(section);
  useEffect(() => seen(editing));
  return (
    <TableEditForm
      relationships={[]}
      section={shown}
      onSectionChange={setShown}
      savedProfilerId={null}
      domainChoices={[]}
      editingTable={editing!}
      savedTable={null}
      setEditingTable={setEditing}
      editingColumnTypes={{}}
      cacheTtlEdits={{}}
      setCacheTtlEdits={vi.fn()}
      sources={[]}
      roles={[]}
      dataProducts={[]}
      settings={null}
      saving={false}
      generateTableDescription={vi.fn()}
      generateColumnDescription={vi.fn()}
      cancelEditing={vi.fn()}
      handleSaveEdit={vi.fn()}
      updateEditCol={vi.fn()}
    />
  );
}

const renderForm = (tags: CopiedTag[], section: TableSection = "columns", table = makeTable()) =>
  render(<Form table={table} section={section} />, { mocks: [copies(tags)] });

describe("TableEditForm: the tags a save copies to its columns (REQ-1375)", () => {
  it("lists each with the column it comes from, ticked", async () => {
    renderForm([PII, { ...PII, tagId: "secret", sources: [], hidden: 2 }]);
    const pii = await screen.findByLabelText("pii on contact, from crm.public.customers.email");
    expect(pii).toBeChecked();
    expect(
      screen.getByLabelText("secret on contact, from columns you cannot read"),
    ).toBeInTheDocument();
    expect(asked).toHaveBeenCalledWith({
      input: expect.objectContaining({
        domainId: "dom",
        viewSql: "SELECT email AS contact FROM customers",
        columns: [{ name: "contact", alias: null, visibleTo: [] }],
      }),
    });
  });

  it("sends one taken off as declined, and not once it is put back", async () => {
    renderForm([PII]);
    const pii = await screen.findByTestId("copied-tag-contact-pii");
    await userEvent.click(pii);
    expect(pii).not.toBeChecked();
    expect(buildTableUpdateInput(held()).declinedTags).toEqual([
      { column: "contact", tagId: "pii" },
    ]);
    await userEvent.click(pii);
    expect(buildTableUpdateInput(held()).declinedTags).toEqual([]);
  });

  it("says on every other section that there are some, and leads to them", async () => {
    renderForm([PII], "identity");
    const line = await screen.findByTestId("copied-tags-line");
    expect(line).toHaveTextContent("Tags that saving copies to its columns: 1");
    await userEvent.click(screen.getByRole("button", { name: "Review" }));
    expect(await screen.findByTestId("copied-tag-contact-pii")).toBeInTheDocument();
  });

  it("asks nothing of a table with no column made from another", async () => {
    asked.mockClear();
    renderForm([PII], "columns", makeTable({ viewSql: null }));
    await waitFor(() => expect(screen.getByTestId("table-section-columns-panel")).toBeVisible());
    expect(asked).not.toHaveBeenCalled();
    expect(screen.queryByTestId("copied-tags")).toBeNull();
  });
});
