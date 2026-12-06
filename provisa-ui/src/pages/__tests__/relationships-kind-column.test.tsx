// Copyright (c) 2026 Kenneth Stott
// Canary: e0cc9876-7399-47db-983d-3eb6952b0d42
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2371 (amended 2026-12-05): the Relationships list shows each relationship's kind in its own
// Kind column, sortable and filterable as the Rel type column is; a kind no steward has confirmed
// reads as suggested, distinct from a confirmed one.

import { afterEach, describe, it, expect, vi } from "vitest";
import { screen, fireEvent } from "@testing-library/react";
import { render } from "../../test-utils/render";
import { RelationshipsPage } from "../RelationshipsPage";

const BASE = {
  targetFunctionName: null,
  functionArg: null,
  viaTableName: null,
  cypherType: null,
  computedCypherAlias: null,
  properties: [] as string[],
  sourceDomainId: "shop",
  materialize: false,
  refreshInterval: 300,
  alias: null,
  graphqlAlias: null,
  shape: "direct",
  autoSuggested: false,
  cardinality: "many-to-one",
  targetColumn: "id",
};
const RELS = {
  relationships: [
    {
      ...BASE,
      id: "r-identity",
      sourceTableId: 1,
      targetTableId: 2,
      sourceTableName: "accounts",
      targetTableName: "customers",
      sourceColumn: "customer_id",
      cardinality: "one-to-one",
      relationKind: "identity",
      relationKindConfirmed: true,
    },
    {
      ...BASE,
      id: "r-lookup",
      sourceTableId: 3,
      targetTableId: 4,
      sourceTableName: "orders",
      targetTableName: "statuses",
      sourceColumn: "status_code",
      relationKind: "lookup",
      relationKindConfirmed: false,
    },
    {
      ...BASE,
      id: "r-related",
      sourceTableId: 3,
      targetTableId: 2,
      sourceTableName: "orders",
      targetTableName: "customers",
      sourceColumn: "customer_id",
      relationKind: "related",
      relationKindConfirmed: true,
    },
  ],
  loading: false,
  refetch: vi.fn(),
};
const table = (id: number, tableName: string) => ({
  id,
  domainId: "shop",
  sourceId: "shop-db",
  schemaName: "shop",
  tableName,
  alias: null,
  columns: [],
});
const TABLES = {
  refetch: () => Promise.resolve(),
  tables: [table(1, "accounts"), table(2, "customers"), table(3, "orders"), table(4, "statuses")],
  loading: false,
};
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
  useDomains: () => ({ domains: [] }),
  useUpsertRelationship: () => ({ upsertRelationship: vi.fn() }),
  useDeleteRelationship: () => ({ deleteRelationship: vi.fn() }),
  useDeleteRelationships: () => vi.fn(),
}));
vi.mock("../../context/AuthContext", () => ({ useAuth: () => ({ capabilities: [] }) }));
vi.mock("../../context/DomainFilterContext", () => ({ useDomainFilter: () => FILTER }));
vi.mock("../../api/admin", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../api/admin")>()),
  fetchRejectedCount: vi.fn().mockResolvedValue(0),
  fetchSettings: vi.fn().mockResolvedValue({
    naming: { convention: "apollo_graphql", use_domains: false, default_domain: "" },
  }),
  fetchDiscoveryRuns: vi.fn().mockResolvedValue([]),
}));
vi.mock("../../api/actions", () => ({
  fetchActions: vi.fn().mockResolvedValue({ functions: [], webhooks: [] }),
}));
vi.mock("../../components/TagControl", () => ({ TagControl: () => null }));

const kindCell = (id: string) => screen.getByTestId(`relationship-kind-${id}`);
const listedKinds = () =>
  [...document.querySelectorAll("[data-testid^='relationship-kind-']")].map(
    (el) => el.textContent,
  );

describe("the Kind column of the Relationships list", () => {
  it("has a Kind header beside Rel type", async () => {
    render(<RelationshipsPage />);
    await screen.findByTestId("relationship-kind-r-identity");
    const headers = [...document.querySelectorAll("thead th")].map((th) => th.textContent);
    const relType = headers.findIndex((h) => h?.startsWith("Rel type"));
    expect(headers[relType + 1]).toMatch(/^Kind/);
  });

  it("names a confirmed kind plainly", async () => {
    render(<RelationshipsPage />);
    const cell = await screen.findByTestId("relationship-kind-r-identity");
    expect(cell).toHaveTextContent(/^Identity$/);
    expect(cell).toHaveAttribute("data-kind-confirmed", "true");
    expect(cell.querySelector("span")).toBeNull();
  });

  it("marks a kind no steward has confirmed as suggested, set apart from a confirmed one", async () => {
    render(<RelationshipsPage />);
    const cell = await screen.findByTestId("relationship-kind-r-lookup");
    expect(cell).toHaveTextContent(/^Suggested: Lookup$/);
    expect(cell).toHaveAttribute("data-kind-confirmed", "false");
    const marked = cell.querySelector("span");
    expect(marked).not.toBeNull();
    expect(marked).toHaveTextContent("Suggested: Lookup");
    expect(getComputedStyle(marked as Element).fontStyle).toBe("italic");
  });

  it("sorts by kind, ascending then descending", async () => {
    render(<RelationshipsPage />);
    await screen.findByTestId("relationship-kind-r-identity");
    fireEvent.click(screen.getByTestId("relationships-sort-kind"));
    expect(listedKinds()).toEqual(["Identity", "Suggested: Lookup", "Related"]);
    fireEvent.click(screen.getByTestId("relationships-sort-kind"));
    expect(listedKinds()).toEqual(["Related", "Suggested: Lookup", "Identity"]);
  });

  it("filters by the kinds ticked in its column filter", async () => {
    render(<RelationshipsPage />);
    await screen.findByTestId("relationship-kind-r-identity");
    fireEvent.click(screen.getByTestId("col-filter-Kind-btn"));
    fireEvent.click(await screen.findByTestId("col-filter-Kind-op"));
    fireEvent.click(await screen.findByRole("option", { name: "is one of", hidden: true }));
    // The checklist offers each kind the list holds, with its count.
    expect(await screen.findByTestId("col-filter-Kind-value-Identity")).toBeInTheDocument();
    expect(screen.getByTestId("col-filter-Kind-value-Lookup")).toBeInTheDocument();
    expect(screen.getByTestId("col-filter-Kind-value-Related")).toBeInTheDocument();
    expect(screen.queryByTestId("col-filter-Kind-value-Hierarchical")).toBeNull();
    fireEvent.click(screen.getByTestId("col-filter-Kind-value-Lookup"));
    fireEvent.click(screen.getByTestId("col-filter-Kind-apply"));
    expect(listedKinds()).toEqual(["Suggested: Lookup"]);
    expect(kindCell("r-lookup")).toBeInTheDocument();
    expect(screen.getByTestId("col-filter-Kind-btn")).toHaveAttribute("data-active", "true");
  });

  it("filters by a kind typed into its column filter", async () => {
    render(<RelationshipsPage />);
    await screen.findByTestId("relationship-kind-r-identity");
    fireEvent.click(screen.getByTestId("col-filter-Kind-btn"));
    fireEvent.change(await screen.findByTestId("col-filter-Kind-a"), {
      target: { value: "related" },
    });
    fireEvent.click(screen.getByTestId("col-filter-Kind-apply"));
    expect(listedKinds()).toEqual(["Related"]);
  });

  it("the page filter finds a relationship by its kind", async () => {
    render(<RelationshipsPage />);
    await screen.findByTestId("relationship-kind-r-identity");
    fireEvent.change(screen.getByTestId("filter-input"), { target: { value: "suggested" } });
    expect(listedKinds()).toEqual(["Suggested: Lookup"]);
  });
});

describe("the Relationships list too narrow for every column", () => {
  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  // The list is 300px wider than its 700px room for each column that gives way still shown.
  function narrowRoom() {
    vi.spyOn(HTMLElement.prototype, "clientWidth", "get").mockImplementation(function (
      this: HTMLElement,
    ) {
      return this.classList.contains("table-scroll") ? 700 : 0;
    });
    vi.spyOn(HTMLElement.prototype, "offsetWidth", "get").mockImplementation(function (
      this: HTMLElement,
    ) {
      if (this.tagName !== "TABLE") return 0;
      return 1000 - 300 * this.querySelectorAll("th.list-col-hidden").length;
    });
    class Watcher {
      private readonly told: () => void;
      constructor(told: () => void) {
        this.told = told;
      }
      observe() {
        queueMicrotask(() => this.told());
      }
      unobserve() {}
      disconnect() {}
    }
    vi.stubGlobal("ResizeObserver", Watcher);
  }

  it("hides each row's cell under a header that gave way, so Kind stays under its header", async () => {
    narrowRoom();
    render(<RelationshipsPage />);
    await screen.findByTestId("relationship-kind-r-identity");
    await vi.waitFor(() =>
      expect(document.querySelectorAll("thead th.list-col-hidden").length).toBeGreaterThan(0),
    );
    const headHidden = [...document.querySelectorAll("thead th")].map((th) =>
      th.classList.contains("list-col-hidden"),
    );
    for (const row of document.querySelectorAll("tbody tr.list-row")) {
      const cellHidden = [...row.children].map((td) => td.classList.contains("list-col-hidden"));
      expect(cellHidden).toEqual(headHidden);
    }
    expect(kindCell("r-identity")).not.toHaveClass("list-col-hidden");
  });
});
