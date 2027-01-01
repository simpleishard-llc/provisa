// Copyright (c) 2026 Kenneth Stott
// Canary: 84d0f6a2-c57e-4b19-a3f8-6e21d9b7c05a
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// The Relationships page lists the relationships the schema build generates, marked, to be read
// and not edited or deleted.

import { describe, it, expect, vi } from "vitest";
import { screen, fireEvent, within } from "@testing-library/react";
import { render } from "../../test-utils/render";
import { RelationshipsPage } from "../RelationshipsPage";
import { fetchRelationshipEdges } from "../../api/entityGraph";
import type { MutationResult } from "../../types/admin";

const rel = (
  id: string,
  source: string,
  column: string,
  target: string,
  more: Record<string, unknown> = {},
) => ({
  id,
  sourceTableId: 1,
  targetTableId: 2,
  sourceTableName: source,
  sourceDomainId: "sales",
  targetTableName: target,
  sourceColumn: column,
  targetColumn: "id",
  cardinality: "many-to-one",
  materialize: false,
  refreshInterval: 300,
  targetFunctionName: null,
  functionArg: null,
  alias: null,
  graphqlAlias: null,
  computedCypherAlias: null,
  autoSuggested: false,
  disableCypher: false,
  parameters: [],
  viaTableName: null,
  shape: "direct",
  properties: [],
  relationKind: "identity",
  relationKindConfirmed: true,
  ...more,
});

// Stable objects: a hook that answered a new array each render would re-run the page's effects.
const RELS = {
  relationships: [
    rel("orders-to-customers", "orders", "customer_id", "customers"),
    rel("entity:party:customers", "customers", "name", "party", {
      targetColumn: "hub_key",
      relationKind: null,
      generated: true,
    }),
  ],
  loading: false,
  refetch: vi.fn(),
};
const TABLES: { tables: unknown[]; loading: boolean; refetch: () => Promise<unknown> } = {
  tables: [],
  loading: false,
  refetch: () => Promise.resolve(),
};
const DOMAINS = { domains: [] };
const UPSERT = { upsertRelationship: vi.fn(async () => ({ success: true, message: "" })) };
const DELETE = {
  deleteRelationship: vi.fn(async (..._args: unknown[]): Promise<MutationResult> => ({
    success: true,
    message: "",
  })),
};
const AUTH = { capabilities: ["create_relationship"] };
const FILTER: { domainsEnabled: boolean; domains: string[]; checkedDomains: Set<string> } = {
  domainsEnabled: false,
  domains: [],
  checkedDomains: new Set<string>(),
};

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
vi.mock("../../components/TagControl", () => ({
  TagControl: ({ relationshipId }: { relationshipId: string }) => (
    <i data-testid={`tags-${relationshipId}`} />
  ),
}));

vi.mock("../../api/entityGraph", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../api/entityGraph")>()),
  fetchRelationshipEdges: vi.fn().mockResolvedValue({ relation_kind: "identity", edges: null }),
}));

const list = () => within(screen.getByTestId("relationships-list"));
const panel = () => within(screen.getByTestId("relationships-split-panel"));

describe("RelationshipsPage: a generated relationship (REQ-2281)", () => {
  it("is listed as generated, with no box to select it by and no tags", () => {
    render(<RelationshipsPage />);
    const row = within(list().getByText("customers.name").closest("tr")!);
    expect(row.getByText("Generated")).toBeInTheDocument();
    expect(list().getAllByText("Generated")).toHaveLength(1);
    expect(screen.getByTestId("list-select-orders-to-customers")).toBeInTheDocument();
    expect(screen.queryByTestId("list-select-entity:party:customers")).toBeNull();
    expect(screen.getByTestId("tags-orders-to-customers")).toBeInTheDocument();
    expect(screen.queryByTestId("tags-entity:party:customers")).toBeNull();
  });

  it("selecting every row selects only the ones a person can delete", () => {
    render(<RelationshipsPage />);
    fireEvent.click(screen.getByTestId("list-select-all"));
    expect(screen.getByTestId("relationships-bulk")).toHaveTextContent("1");
  });

  it("opens its panel on a click, with no edit or delete", () => {
    render(<RelationshipsPage />);
    fireEvent.click(list().getByText("customers.name"));
    expect(screen.getByTestId("relationships-split-title")).toHaveTextContent(
      "entity:party:customers",
    );
    expect(panel().getByTestId("relationship-read-generated")).toHaveTextContent("Generated");
    expect(panel().queryByRole("button", { name: "Edit" })).toBeNull();
    expect(panel().queryByTestId("relationship-detail-delete")).toBeNull();
    // What it yields as entity edges is asked of a stored relationship only.
    fireEvent.click(panel().getByTestId("relationship-section-meaning"));
    expect(panel().getByTestId("relationship-read-meaning")).toBeInTheDocument();
    expect(fetchRelationshipEdges).not.toHaveBeenCalled();

    fireEvent.click(list().getByText("orders.customer_id"));
    expect(panel().getByRole("button", { name: "Edit" })).toBeInTheDocument();
    expect(fetchRelationshipEdges).toHaveBeenCalled();
    fireEvent.click(panel().getByTestId("relationship-section-overview"));
    expect(panel().queryByTestId("relationship-read-generated")).toBeNull();
  });

  it("is found by the page's filter as generated", () => {
    render(<RelationshipsPage />);
    fireEvent.change(screen.getByTestId("filter-input"), { target: { value: "generated" } });
    expect(list().getByText("customers.name")).toBeInTheDocument();
    expect(list().queryByText("orders.customer_id")).toBeNull();
  });
});
