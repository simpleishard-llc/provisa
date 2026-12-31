// Copyright (c) 2026 Kenneth Stott
// Canary: dbd65602-0cb3-4465-a0c1-d0bd62891a4a
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// The Relationships page shows a relationship in the right-hand panel, not under its row: one at a
// time, the row marked, another row swapping it; the forms that add a relationship and that create
// a relationship's reverse open in the same panel, the reverse with a way back.

import { afterEach, describe, it, expect, vi } from "vitest";
import { useLocation } from "react-router-dom";
import { screen, fireEvent, waitFor, within } from "@testing-library/react";
import { render } from "../../test-utils/render";
import { RelationshipsPage } from "../RelationshipsPage";
import type { MutationResult } from "../../types/admin";

const rel = (id: string, source: string, column: string, target: string) => ({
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
});

// Stable objects: a hook that answered a new array each render would re-run the page's effects.
const RELS = {
  relationships: [
    rel("orders-to-customers", "orders", "customer_id", "customers"),
    rel("orders-to-regions", "orders", "region_id", "regions"),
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
vi.mock("../../components/TagControl", () => ({ TagControl: () => null }));

// The detail names the same columns, so a row is looked for in the list.
const rowOf = (text: string) =>
  within(screen.getByTestId("relationships-list")).getByText(text).closest("tr")!;
const panel = () => screen.getByTestId("relationships-split-panel");

describe("RelationshipsPage: the list's search", () => {
  it("lists the relationships matching every word of the search, or either side of or", () => {
    render(<RelationshipsPage />);
    fireEvent.change(screen.getByTestId("filter-input"), {
      target: { value: "customers or payments" },
    });
    const list = within(screen.getByTestId("relationships-list"));
    expect(list.getByText("orders.customer_id")).toBeInTheDocument();
    expect(list.queryByText("orders.region_id")).toBeNull();
  });
});

describe("RelationshipsPage: the right-hand detail panel", () => {
  it("has no panel until a row is chosen, then shows that relationship and marks its row", () => {
    render(<RelationshipsPage />);
    expect(screen.queryByTestId("relationships-split-panel")).toBeNull();

    fireEvent.click(rowOf("orders.customer_id"));
    expect(screen.getByTestId("relationships-split-title")).toHaveTextContent(
      "orders-to-customers",
    );
    expect(rowOf("orders.customer_id").className).toContain("row-selected");
    // Its actions are in the panel, not under the row.
    expect(within(panel()).getByRole("button", { name: "Edit" })).toBeTruthy();
  });

  it("swaps to another row, and closes from the row or the panel's close", () => {
    render(<RelationshipsPage />);
    fireEvent.click(rowOf("orders.customer_id"));
    fireEvent.click(rowOf("orders.region_id"));
    expect(screen.getByTestId("relationships-split-title")).toHaveTextContent("orders-to-regions");
    expect(rowOf("orders.customer_id").className).not.toContain("row-selected");

    fireEvent.click(rowOf("orders.region_id"));
    expect(screen.queryByTestId("relationships-split-panel")).toBeNull();

    fireEvent.click(rowOf("orders.region_id"));
    fireEvent.click(screen.getByTestId("relationships-split-close"));
    expect(screen.queryByTestId("relationships-split-panel")).toBeNull();
  });

  it("opens the add form in the panel, titled, in place of the open relationship", () => {
    render(<RelationshipsPage />);
    fireEvent.click(rowOf("orders.customer_id"));
    fireEvent.click(screen.getByTestId("rels-add-toggle"));
    expect(screen.getByTestId("relationships-split-title")).toHaveTextContent("New relationship");
    expect(within(panel()).getByTestId("add-relationship-form")).toBeTruthy();
    expect(rowOf("orders.customer_id").className).not.toContain("row-selected");
  });

  it("asks a new relationship only for what it needs to exist", () => {
    render(<RelationshipsPage />);
    fireEvent.click(screen.getByTestId("rels-add-toggle"));
    const form = within(screen.getByTestId("add-relationship-form"));
    expect(form.getByTestId("rel-form-id")).toBeTruthy();
    expect(form.getByText("Source Table")).toBeTruthy();
    expect(form.getByText("Cardinality")).toBeTruthy();
    // The rest is edited in the detail the save opens.
    expect(form.queryByTestId("rel-form-alias")).toBeNull();
    expect(form.queryByTestId("rel-form-graphql-alias")).toBeNull();
    expect(form.queryByTestId("rel-form-refresh-interval")).toBeNull();
    expect(form.queryByText(/Materialize/)).toBeNull();
    expect(form.queryByText(/Junction table/)).toBeNull();
  });

  it("opens the reverse form in the panel, with a way back to the relationship", async () => {
    render(<RelationshipsPage />);
    fireEvent.click(rowOf("orders.customer_id"));
    const reverse = within(panel()).getByRole("button", { name: "Generate reverse relationship" });
    await waitFor(() => expect(reverse).toBeEnabled());
    fireEvent.click(reverse);
    expect(await within(panel()).findByTestId("reverse-relationship-form")).toBeTruthy();
    expect(screen.getByTestId("reverse-rel-id")).toHaveValue("customers-to-orders");

    fireEvent.click(screen.getByTestId("reverse-rel-back"));
    expect(screen.queryByTestId("reverse-relationship-form")).toBeNull();
    expect(screen.getByTestId("relationships-split-title")).toHaveTextContent(
      "orders-to-customers",
    );
  });

  it("keeps the form open on a refused save and says why", async () => {
    UPSERT.upsertRelationship.mockResolvedValueOnce({
      success: false,
      message: "Alias 'PLACED_BY' already exists for source table 'orders'",
    });
    render(<RelationshipsPage />);
    fireEvent.click(rowOf("orders.customer_id"));
    fireEvent.click(within(panel()).getByRole("button", { name: "Edit" }));
    fireEvent.click(within(panel()).getByRole("button", { name: "Save" }));
    expect(await screen.findByTestId("form-problem")).toHaveTextContent(
      "Alias 'PLACED_BY' already exists for source table 'orders'",
    );
    // Still the form, not the detail it would return to after a save.
    expect(within(panel()).getByRole("button", { name: "Save" })).toBeTruthy();
    expect(DELETE.deleteRelationship).not.toHaveBeenCalled();
  });

  it("keeps Escape from dropping a form that is being typed into", () => {
    render(<RelationshipsPage />);
    fireEvent.click(rowOf("orders.customer_id"));
    fireEvent.click(within(panel()).getByRole("button", { name: "Edit" }));
    fireEvent.keyDown(panel(), { key: "Escape" });
    expect(screen.getByTestId("relationships-split-panel")).toBeTruthy();

    fireEvent.click(within(panel()).getByRole("button", { name: "Cancel" }));
    fireEvent.keyDown(panel(), { key: "Escape" });
    expect(screen.queryByTestId("relationships-split-panel")).toBeNull();
  });
});

describe("RelationshipsPage: the domain filter", () => {
  const regions = RELS.relationships[1];
  afterEach(() => {
    RELS.relationships[1] = regions;
    Object.assign(FILTER, { domainsEnabled: false, domains: [], checkedDomains: new Set() });
    TABLES.tables = [];
  });

  it("keeps a relationship whose source or target table is in a checked domain", () => {
    // Both start in sales; only the customers table is in finance, and regions is its own table.
    RELS.relationships[1] = { ...regions, targetTableId: 3 };
    TABLES.tables = [
      { id: 2, domainId: "finance", tableName: "customers", schemaName: "public", columns: [] },
    ];
    Object.assign(FILTER, {
      domainsEnabled: true,
      domains: ["sales", "finance"],
      checkedDomains: new Set(["finance"]),
    });
    const { unmount } = render(<RelationshipsPage />);
    const list = within(screen.getByTestId("relationships-list"));
    // Its target is in finance: kept. Its target, regions, is in no checked domain: dropped.
    expect(list.getByText("orders.customer_id")).toBeTruthy();
    expect(list.queryByText("orders.region_id")).toBeNull();
    unmount();

    FILTER.checkedDomains = new Set(["sales"]);
    render(<RelationshipsPage />);
    const both = within(screen.getByTestId("relationships-list"));
    // Their source, orders, is in sales: both kept.
    expect(both.getByText("orders.customer_id")).toBeTruthy();
    expect(both.getByText("orders.region_id")).toBeTruthy();
  });
});

// A graph's relationship links here: the page opens with that relationship in its panel.
describe("RelationshipsPage opened on a relationship", () => {
  it("shows the linked relationship and marks its row", () => {
    render(<RelationshipsPage />, {
      initialEntries: ["/relationships?relationship=orders-to-regions"],
    });
    expect(screen.getByTestId("relationships-split-title")).toHaveTextContent("orders-to-regions");
    expect(rowOf("orders.region_id").className).toContain("row-selected");
  });
});

// REQ-2145: a delete that re-homes key refs off a tagged term asks first: what each column loses,
// then the delete again with each lost tag confirmed.
describe("RelationshipsPage: a delete that takes tags off columns", () => {
  it("asks, then deletes with the lost tags confirmed", async () => {
    DELETE.deleteRelationship
      .mockResolvedValueOnce({
        success: false,
        message: "loses tags",
        code: "tag.move_loses",
        params: {
          columns: [
            { column: "customer_id", table: "pg.public.orders", loses: ["pii"], gains: [] },
          ],
        },
      })
      .mockResolvedValueOnce({ success: true, message: "" });
    render(<RelationshipsPage />);
    fireEvent.click(rowOf("orders.customer_id"));
    fireEvent.click(within(panel()).getByRole("button", { name: "Delete" }));
    fireEvent.click(
      within(await screen.findByRole("dialog")).getByRole("button", { name: "Delete" }),
    );
    expect(await screen.findByTestId("glossary-tag-loss")).toHaveTextContent("Loses: pii");
    fireEvent.click(screen.getByTestId("glossary-tag-loss-move"));
    await waitFor(() =>
      expect(DELETE.deleteRelationship).toHaveBeenLastCalledWith("orders-to-customers", {
        confirm_tag_loss: ["pii"],
      }),
    );
  });
});

// REQ-2366 (amended 2026-12-28): the relationship detail has four tabs, viewing and editing.
describe("RelationshipsPage: the detail's four tabs", () => {
  const Where = () => {
    const { pathname, search } = useLocation();
    return <output data-testid="where">{`${pathname}${search}`}</output>;
  };
  const open = (address: string) =>
    render(
      <>
        <RelationshipsPage />
        <Where />
      </>,
      { initialEntries: [address] },
    );
  const where = () => screen.getByTestId("where").textContent;
  const tabs = () =>
    within(panel())
      .getAllByRole("tab")
      .map((tab) => tab.textContent);
  const selected = () => within(panel()).getByRole("tab", { selected: true }).textContent;
  const FOUR = ["Overview", "Join", "Names", "Meaning"];
  const choose = (section: string) =>
    fireEvent.click(within(panel()).getByTestId(`relationship-section-${section}`));

  it("shows a foreign key with no junction on the same four tabs, Overview first", () => {
    open("/relationships?relationship=orders-to-customers");
    expect(tabs()).toEqual(FOUR);
    expect(selected()).toBe("Overview");
    expect(within(panel()).getByText("orders.customer_id → customers.id")).toBeVisible();
    choose("join");
    expect(within(panel()).getByText("Direct join, no junction")).toBeVisible();
    expect(within(panel()).queryByText("orders.customer_id → customers.id")).toBeNull();
  });

  it("keeps the open tab in the address, across another relationship and into the form", async () => {
    open("/relationships?relationship=orders-to-customers");
    choose("join");
    await waitFor(() =>
      expect(where()).toBe("/relationships?relationship=orders-to-customers&section=join"),
    );
    fireEvent.click(rowOf("orders.region_id"));
    await waitFor(() =>
      expect(where()).toBe("/relationships?relationship=orders-to-regions&section=join"),
    );
    expect(selected()).toBe("Join");
    fireEvent.click(within(panel()).getByRole("button", { name: "Edit" }));
    expect(tabs().slice(2)).toEqual(FOUR.slice(2));
    expect(within(panel()).getByTestId("rel-edit-source-column")).toBeInTheDocument();
  });

  it("opens on the tab the address names", () => {
    open("/relationships?relationship=orders-to-customers&section=meaning");
    expect(selected()).toBe("Meaning");
    expect(within(panel()).getByTestId("relationship-read-meaning")).toBeInTheDocument();
  });

  it("counts on a tab not in view the field Save would refuse there", () => {
    open("/relationships?relationship=orders-to-customers&section=meaning");
    fireEvent.click(within(panel()).getByRole("button", { name: "Edit" }));
    expect(within(panel()).queryByTestId("relationship-section-meaning-errors")).toBeNull();
    // The page's relationship is many-to-one, which cannot be the same entity.
    fireEvent.click(within(panel()).getByTestId("relationship-same-entity"));
    choose("names");
    expect(within(panel()).getByTestId("relationship-section-meaning-errors")).toHaveTextContent(
      "1",
    );
    expect(within(panel()).queryByTestId("relationship-section-names-errors")).toBeNull();
    // What was set on a tab is kept while another is in view.
    choose("meaning");
    expect(within(panel()).getByTestId("relationship-same-entity")).toBeChecked();
    expect(within(panel()).getByRole("button", { name: "Save" })).toBeEnabled();
  });

  it("shows the four sections together, with no tabs, while the panel is expanded", () => {
    open("/relationships?relationship=orders-to-customers&section=names");
    const expand = screen.getByTestId("relationships-split-expand");
    fireEvent.click(expand);
    expect(within(panel()).queryByRole("tab")).toBeNull();
    for (const section of ["overview", "join", "names", "meaning"])
      expect(
        within(panel()).getByTestId(`relationship-section-${section}-panel`),
      ).toBeInTheDocument();
    fireEvent.click(within(panel()).getByRole("button", { name: "Edit" }));
    expect(within(panel()).getByTestId("relationship-same-entity")).toBeInTheDocument();
    expect(within(panel()).getByTestId("rel-edit-source-column")).toBeInTheDocument();
    fireEvent.click(expand);
    expect(selected()).toBe("Names");
  });
});
