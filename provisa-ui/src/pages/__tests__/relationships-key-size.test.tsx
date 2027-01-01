// Copyright (c) 2026 Kenneth Stott
// Canary: 51b2242f-ded7-41fd-8164-2a9b293423ab
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-826 (KEY COLUMNS MUST DECLARE A SIZE): a relationship's forms give a key column that is
// numeric with no precision and scale its size, where the key is declared. Saving the relationship
// saves the size on the column's table first; a size that is refused is said, and nothing else is
// saved.

import { describe, it, expect, vi, beforeEach } from "vitest";
import { screen, fireEvent, within, waitFor } from "@testing-library/react";
import { act, renderHook } from "@testing-library/react";
import { render } from "../../test-utils/render";
import { AddRelationshipForm } from "../../components/relationships/AddRelationshipForm";
import { ProposalEditDialog } from "../../components/relationships/ProposalEditDialog";
import { EMPTY_FORM } from "../../components/relationships/relationship-types";
import { useRunProposals } from "../../components/relationships/useRunProposals";
import type { DiscoveryRun, RunProposal } from "../../api/admin";
import type { ListedTable, RegisteredTable } from "../../types/admin";
import { RelationshipsPage } from "../RelationshipsPage";

function column(columnName: string, dataType: string, subtype: string | null = null) {
  return { columnName, dataType, subtype, visibleTo: [], writableBy: [], masks: [] };
}

const FORWARD = {
  id: "access-to-customer",
  sourceTableId: 1,
  targetTableId: 2,
  sourceTableName: "shop_access",
  sourceDomainId: "shop",
  targetTableName: "customers",
  sourceColumn: "customer_id",
  targetColumn: "id",
  cardinality: "many-to-one",
  materialize: false,
  refreshInterval: 300,
  targetFunctionName: null,
  functionArg: null,
  alias: "BY_CUSTOMER",
  graphqlAlias: null,
  computedCypherAlias: null,
  autoSuggested: false,
  disableCypher: false,
  parameters: [],
  viaTableId: null,
  viaTableName: null,
  shape: "direct",
  properties: [],
};

const RELS = { relationships: [FORWARD], loading: false, refetch: vi.fn() };
const TABLES = {
  refetch: () => Promise.resolve(),
  tables: [
    {
      id: 1,
      domainId: "shop",
      sourceId: "shop_access",
      schemaName: "default",
      tableName: "shop_access",
      alias: "access_log",
      columns: [column("customer_id", "bigint"), column("branch", "NUMBER")],
    },
    {
      id: 2,
      domainId: "shop",
      sourceId: "shop-db",
      schemaName: "shop",
      tableName: "customers",
      alias: null,
      columns: [column("id", "numeric"), column("price", "numeric", "money")],
    },
  ],
  loading: false,
};
const DOMAINS = { domains: [] };
const UPSERT = {
  upsertRelationship: vi.fn<(input: Record<string, unknown>, isNew: boolean) => Promise<unknown>>(),
};
const DELETE = { deleteRelationship: vi.fn() };
const AUTH = { capabilities: ["create_relationship"] };
const FILTER = { domainsEnabled: false, domains: [], checkedDomains: new Set<string>() };

// The tables read whole, as the size is saved on one, and the table save.
const UPDATE = { updateTable: vi.fn<(input: Record<string, unknown>) => Promise<unknown>>() };
vi.mock("../../hooks/useTableQueries", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../hooks/useTableQueries")>()),
  useReadTableDetails: () => async () =>
    TABLES.tables.map(
      (t) =>
        ({
          ...t,
          version: 7,
          roleTtl: [],
          rootFields: {},
          computedColumns: [],
        }) as unknown as RegisteredTable,
    ),
  useUpdateTable: () => UPDATE,
}));
const DECIDE = vi.hoisted(() => ({ apply: vi.fn(), proposals: vi.fn() }));
vi.mock("../../hooks/useAdminQueries", () => ({
  // REQ-2249: no code resolver set is in service here.
  useCodeResolvers: () => ({
    codeResolvers: [],
    loading: false,
    saveCodeResolver: vi.fn(),
    retireCodeResolver: vi.fn(),
  }),
  useRelationships: () => RELS,
  useAllRelationships: () => RELS,
  useTables: () => TABLES,
  useDomains: () => DOMAINS,
  useUpsertRelationship: () => UPSERT,
  useDeleteRelationship: () => DELETE,
  useDeleteRelationships: () => vi.fn(),
}));
vi.mock("../../context/AuthContext", () => ({ useAuth: () => AUTH }));
vi.mock("../../context/DomainFilterContext", () => ({ useDomainFilter: () => FILTER }));
vi.mock("../../api/admin", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../api/admin")>()),
  applyRunDecisions: DECIDE.apply,
  fetchRunProposals: DECIDE.proposals,
  fetchRejectedCount: vi.fn().mockResolvedValue(0),
  // REQ-194: the reverse is offered once the GraphQL convention its alias is named by is read.
  fetchSettings: vi.fn().mockResolvedValue({
    naming: { convention: "apollo_graphql", use_domains: false, default_domain: "" },
  }),
}));
vi.mock("../../hooks/useNameSuggestions", () => ({
  useSuggestReverseRelAlias: () => async () => ({
    graphqlAlias: "byCustomerBy",
    cypherAlias: "BY_CUSTOMER_BY",
  }),
}));
vi.mock("../../api/actions", () => ({
  fetchActions: vi.fn().mockResolvedValue({ functions: [], webhooks: [] }),
}));
vi.mock("../../components/TagControl", () => ({ TagControl: () => null }));

const panel = () => screen.getByTestId("relationships-split-panel");
const listed = TABLES.tables as unknown as ListedTable[];
const SIZE = "rel-key-size-customers-id";

/** Give the column whose size control is ``testId`` a precision and a scale. */
function give(testId: string, precision: string, scale: string) {
  const fields = within(screen.getByTestId(testId));
  fireEvent.change(fields.getByRole("textbox", { name: "Precision" }), {
    target: { value: precision },
  });
  fireEvent.change(fields.getByRole("textbox", { name: "Scale" }), { target: { value: scale } });
}

function openEdit() {
  render(<RelationshipsPage />);
  fireEvent.click(
    within(screen.getByTestId("relationships-list")).getByText("shop_access.customer_id"),
  );
  fireEvent.click(within(panel()).getByRole("button", { name: "Edit" }));
  fireEvent.click(within(panel()).getByTestId("relationship-section-join"));
}

beforeEach(() => {
  UPSERT.upsertRelationship.mockReset();
  UPDATE.updateTable.mockReset();
  DECIDE.apply.mockReset();
  DECIDE.proposals.mockReset();
});

describe("editing a relationship keyed on a numeric with no size", () => {
  it("asks for the size of that column alone, and saves it before the relationship", async () => {
    UPDATE.updateTable.mockResolvedValue({ success: true, message: "" });
    UPSERT.upsertRelationship.mockResolvedValue({ success: true, message: "" });
    openEdit();
    expect(screen.getAllByTestId(/^rel-key-size-/)).toHaveLength(1);
    expect(screen.getByText("Size of customers.id")).toBeInTheDocument();
    give(SIZE, "10", "0");
    fireEvent.click(within(panel()).getByRole("button", { name: "Save" }));
    await waitFor(() => expect(UPSERT.upsertRelationship).toHaveBeenCalledTimes(1));
    expect(UPDATE.updateTable).toHaveBeenCalledTimes(1);
    expect(UPDATE.updateTable.mock.calls[0][0]).toMatchObject({
      tableName: "customers",
      version: 7,
      columns: [
        { name: "id", dataType: "numeric(10,0)" },
        { name: "price", dataType: "numeric", subtype: "money" },
      ],
    });
    expect(UPDATE.updateTable.mock.invocationCallOrder[0]).toBeLessThan(
      UPSERT.upsertRelationship.mock.invocationCallOrder[0],
    );
  });

  it("says why a size was refused, and saves no relationship", async () => {
    UPDATE.updateTable.mockResolvedValue({ success: false, message: "no right to edit customers" });
    openEdit();
    give(SIZE, "10", "0");
    fireEvent.click(within(panel()).getByRole("button", { name: "Save" }));
    expect(await screen.findByTestId("form-problem")).toHaveTextContent(
      "no right to edit customers",
    );
    expect(UPSERT.upsertRelationship).not.toHaveBeenCalled();
  });

  it("says the server's refusal by name when no size was given", async () => {
    UPSERT.upsertRelationship.mockResolvedValue({
      success: false,
      message: "in English",
      code: "schema.key_column_unsized",
      params: { table: "customers", columns: "id" },
    });
    openEdit();
    fireEvent.click(within(panel()).getByRole("button", { name: "Save" }));
    expect(await screen.findByTestId("form-problem")).toHaveTextContent(
      "Table 'customers' has a key on a numeric column with no precision and scale: id. Give the column a size.",
    );
    expect(UPDATE.updateTable).not.toHaveBeenCalled();
  });
});

describe("adding a relationship", () => {
  it("asks for the size of each column of a composite key that has none", () => {
    const setForm = vi.fn();
    const form = {
      ...EMPTY_FORM,
      sourceTableId: "access_log",
      sourceColumn: "customer_id,branch",
      targetTableId: "customers",
      targetColumn: "id,price",
    };
    render(
      <AddRelationshipForm
        form={form}
        setForm={setForm}
        tables={listed}
        functions={[]}
        saving={null}
        problem=""
        onSave={vi.fn()}
        onCancel={vi.fn()}
      />,
    );
    expect(screen.getAllByTestId(/^rel-key-size-/).map((e) => e.dataset.testid)).toEqual([
      "rel-key-size-access_log-branch",
      SIZE,
    ]);
    give("rel-key-size-access_log-branch", "12", "0");
    expect(setForm).toHaveBeenLastCalledWith({
      ...form,
      keySizes: { access_log: { branch: "numeric(12,0)" } },
    });
  });
});

describe("accepting a suggested relationship", () => {
  it("takes the size in the suggestion's edit dialog", () => {
    const onSave = vi.fn();
    render(
      <ProposalEditDialog
        name="orders-customers"
        cardinality="many-to-one"
        columns={null}
        tables={listed}
        ends={[
          { table: "access_log", columns: "customer_id" },
          { table: "customers", columns: "id" },
        ]}
        edit={undefined}
        onSave={onSave}
        onClose={vi.fn()}
      />,
    );
    give(SIZE, "10", "0");
    fireEvent.click(screen.getByTestId("proposal-edit-save"));
    expect(onSave).toHaveBeenCalledWith({ key_sizes: { customers: { id: "numeric(10,0)" } } });
  });

  it("saves the size before it sends the decision, which does not carry it", async () => {
    UPDATE.updateTable.mockResolvedValue({ success: true, message: "" });
    DECIDE.apply.mockResolvedValue([{ id: 1, action: "accept", ok: true }]);
    const decidable = { acceptable: true, decidable: true, reason: null };
    const proposal = { ...decidable, id: 1, score: 0.9, check: "passed" };
    DECIDE.proposals.mockResolvedValue({
      proposals: [{ ...proposal, confidence: 1, needs_columns: false } as unknown as RunProposal],
      threshold: 0.5,
      kept_at: 0.5,
      score_filter: null,
    });
    const run = { id: 3, status: "done" } as unknown as DiscoveryRun;
    const onApplied = vi.fn();
    const { result } = renderHook(() => useRunProposals(run, onApplied));
    await waitFor(() => expect(result.current.proposals).toHaveLength(1));
    act(() => result.current.setEdit(1, { key_sizes: { customers: { id: "numeric(10,0)" } } }));
    await act(() => result.current.apply(new Set([1])));
    expect(UPDATE.updateTable).toHaveBeenCalledTimes(1);
    expect(DECIDE.apply).toHaveBeenCalledWith(3, { accept: [{ id: 1 }], not_again: [] });
  });
});

describe("+ Relationship by a person who may not create it in the domain", () => {
  it("says the request was sent, and opens no relationship", async () => {
    UPSERT.upsertRelationship.mockResolvedValue({
      success: true,
      message: "Queued as request #7.",
      code: "schema.relationship_request_queued",
      params: { id: 7, required: 2 },
    });
    render(<RelationshipsPage />, {
      initialEntries: [
        "/relationships?add=same-entity&source=1&sourceColumn=branch&target=2&targetColumn=price",
      ],
    });
    fireEvent.change(await screen.findByTestId("rel-form-id"), { target: { value: "mine" } });
    fireEvent.click(screen.getByTestId("rel-form-save"));
    expect(await screen.findByTestId("rels-discover-msg")).toHaveTextContent(/request #7/);
    expect(screen.queryByTestId("add-relationship-form")).toBeNull();
  });
});
