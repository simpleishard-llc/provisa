// Copyright (c) 2026 Kenneth Stott
// Canary: da6f937d-1ca6-4cae-ab63-a8eb6f2cdd5e
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2367: the Relationships page holds 10,000 relationships and draws one page of rows; its
// filter and sort run over all of them.

import { describe, it, expect, vi } from "vitest";
import { fireEvent, render, screen } from "../../test-utils/render";

const COUNT = 10_000;
const pad = (i: number) => String(i).padStart(5, "0");
const REL_LIST = Array.from({ length: COUNT }, (_, i) => ({
  id: `rel_${pad(i)}`,
  sourceTableId: 1,
  targetTableId: 2,
  sourceTableName: `src_${pad(i)}`,
  sourceDomainId: "shop",
  targetTableName: "customers",
  sourceColumn: "customer_id",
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
  viaTableId: null,
  viaTableName: null,
  shape: "direct",
  properties: [],
}));

const RELS = { relationships: REL_LIST, loading: false, refetch: vi.fn() };
const TABLES = { tables: [], loading: false, refetch: () => Promise.resolve() };
const DOMAINS = { domains: [] };
const AUTH = { capabilities: ["create_relationship"] };
const FILTER = { domainsEnabled: false, domains: [], checkedDomains: new Set<string>() };

vi.mock("../../hooks/useAdminQueries", () => ({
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
vi.mock("../../context/AuthContext", () => ({ useAuth: () => AUTH }));
vi.mock("../../context/DomainFilterContext", () => ({ useDomainFilter: () => FILTER }));
vi.mock("../../api/admin", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../api/admin")>()),
  fetchRejectedCount: vi.fn().mockResolvedValue(0),
}));
vi.mock("../../api/actions", () => ({
  fetchActions: vi.fn().mockResolvedValue({ functions: [], webhooks: [] }),
}));
vi.mock("../../components/TagControl", () => ({ TagControl: () => null }));

import { RelationshipsPage } from "../RelationshipsPage";

const rows = () => document.querySelectorAll("tbody tr.list-row");

describe("REQ-2367 RelationshipsPage with 10,000 relationships", () => {
  it("draws at most one page of rows", () => {
    render(<RelationshipsPage />);
    expect(rows().length).toBe(50);
    expect(screen.getByTestId("relationships-pager")).toBeInTheDocument();
  });

  it("its filter finds a relationship on a later page", () => {
    render(<RelationshipsPage />);
    expect(screen.queryByTestId("relationship-rel-type-rel_09999")).toBeNull();
    fireEvent.change(screen.getByTestId("filter-input"), { target: { value: "src_09999" } });
    expect(screen.getByTestId("relationship-rel-type-rel_09999")).toBeInTheDocument();
  });

  it("its sort orders across pages", () => {
    render(<RelationshipsPage />);
    // The list opens sorted by source; a second press turns it descending.
    fireEvent.click(screen.getByTestId("relationships-sort-source"));
    expect(screen.getByTestId("relationship-rel-type-rel_09999")).toBeInTheDocument();
    expect(rows().length).toBe(50);
  });
});
