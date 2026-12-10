// Copyright (c) 2026 Kenneth Stott
// Canary: 630bb163-4b22-49e5-8401-60ff6741ee26
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2141: a term's Unlinked tables finding opens the Relationships page on what it needs: a
// relationship in edit (`edit` on its link), or + Relationship filled to declare two tables the
// same entity (`add=same-entity`). Each acts once and leaves the URL.

import { describe, expect, it, vi } from "vitest";
import { screen, waitFor, within } from "@testing-library/react";
import { render } from "../test-utils/render";
import { RelationshipsPage } from "../pages/RelationshipsPage";
import { relationshipRowTexts } from "../components/relationships/relationship-types";
import i18n from "../i18n";
import type { Relationship } from "../types/admin";

const table = (id: number, name: string) => ({
  id,
  domainId: "sales",
  tableName: name,
  schemaName: "public",
  description: "",
  columns: [{ columnName: "id" }, { columnName: "order_id" }],
});
const rel = (id: number, source: string, target: string) => ({
  id,
  sourceTableId: id,
  targetTableId: 9,
  sourceTableName: source,
  sourceDomainId: "sales",
  targetTableName: target,
  sourceColumn: "k",
  targetColumn: "id",
  cardinality: "many-to-one",
  materialize: false,
  refreshInterval: 300,
  targetFunctionName: null,
  functionArg: null,
  alias: null,
  graphqlAlias: null,
  physicalName: null,
  computedCypherAlias: null,
  cypherType: null,
  autoSuggested: false,
  disableCypher: false,
  sameEntity: false,
  viaTableId: null,
  viaTableName: null,
  shape: "direct",
  properties: [],
  viaSourceColumn: null,
  viaTargetColumn: null,
  viaTypeColumn: null,
  viaTypeValue: null,
  viaLabelSource: null,
  parameters: [],
});
const RELS = {
  relationships: [rel(1, "orders", "customers"), rel(2, "returns", "customers")],
  loading: false,
  refetch: vi.fn(),
};
const TABLES = {
  tables: [table(1, "orders"), table(2, "returns"), table(9, "customers")],
  loading: false,
  refetch: () => Promise.resolve(),
};
const DOMAINS = { domains: [{ id: "sales", description: "" }] };
const AUTH = { capabilities: ["create_relationship"], actingRoles: [] };
const FILTER = { domainsEnabled: false, domains: [], checkedDomains: new Set<string>() };

vi.mock("../hooks/useAdminQueries", () => ({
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
  useUpsertRelationship: () => ({ upsertRelationship: vi.fn() }),
  useDeleteRelationship: () => ({ deleteRelationship: vi.fn() }),
  useDeleteRelationships: () => vi.fn(),
}));
vi.mock("../context/AuthContext", () => ({ useAuth: () => AUTH }));
vi.mock("../context/DomainFilterContext", () => ({ useDomainFilter: () => FILTER }));
vi.mock("../api/admin", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api/admin")>()),
  fetchRejectedCount: vi.fn().mockResolvedValue(0),
}));
vi.mock("../api/actions", () => ({
  fetchActions: vi.fn().mockResolvedValue({ functions: [], webhooks: [] }),
}));
vi.mock("../components/TagControl", () => ({ TagControl: () => null }));

describe("RelationshipsPage opened from an Unlinked tables finding", () => {
  it("opens the relationship's detail in edit", async () => {
    render(<RelationshipsPage />, {
      initialEntries: ["/relationships?relationship=2&edit=1"],
    });
    const panel = await screen.findByTestId("relationships-split-panel");
    expect(await within(panel).findByTestId("relationship-same-entity")).not.toBeChecked();
  });

  it("opens + Relationship filled to declare two tables the same entity", async () => {
    render(<RelationshipsPage />, {
      initialEntries: [
        "/relationships?add=same-entity&source=1&sourceColumn=id&target=9&targetColumn=order_id",
      ],
    });
    const form = await screen.findByTestId("add-relationship-form");
    expect(within(form).getByTestId("rel-form-source-table")).toHaveValue("orders");
    expect(within(form).getByTestId("rel-form-source-column")).toHaveValue("id");
    expect(within(form).getByTestId("rel-form-target-table")).toHaveValue("customers");
    expect(within(form).getByTestId("rel-form-target-column")).toHaveValue("order_id");
    expect(within(form).getByTestId("rel-form-cardinality")).toHaveValue(
      i18n.t("addRelationshipForm.cardinalityOneToOne"),
    );
    await waitFor(() => expect(within(form).getByTestId("rel-form-same-entity")).toBeChecked());
  });

  it("finds a relationship by its id", () => {
    const r = { ...rel(2, "returns", "customers"), id: "shelter-breed-to-pets" };
    expect(
      relationshipRowTexts(r as unknown as Relationship, i18n.t.bind(i18n), {}, false),
    ).toContain("shelter-breed-to-pets");
  });
});
