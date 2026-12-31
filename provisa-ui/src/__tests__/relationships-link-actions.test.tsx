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
import { fireEvent, screen, waitFor, within } from "@testing-library/react";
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
  columns: [{ columnName: "id" }, { columnName: "order_id" }, { columnName: "region" }],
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
const COMPOSITE = { sourceColumn: "id,region", targetColumn: "order_id,region" };
const RELS = {
  relationships: [
    rel(1, "orders", "customers"),
    rel(2, "returns", "customers"),
    { ...rel(3, "orders", "customers"), sourceTableId: 1, ...COMPOSITE },
    {
      ...rel(4, "returns", "customers"),
      sourceTableId: 2,
      sourceColumn: "id,region",
      viaTableId: 1,
      viaTableName: "orders",
      viaSourceColumn: "id,region",
      viaTargetColumn: "order_id",
      shape: "junction",
    },
  ],
  loading: false,
  refetch: vi.fn(),
};
const TABLES = {
  tables: [table(1, "orders"), table(2, "returns"), table(9, "customers")],
  loading: false,
  refetch: () => Promise.resolve(),
};
const { UPSERT } = vi.hoisted(() => ({
  UPSERT: vi.fn().mockResolvedValue({ success: true, message: "" }),
}));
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
  useUpsertRelationship: () => ({ upsertRelationship: UPSERT }),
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

/** The columns a key column picker shows selected, in order. */
const selectedColumns = (form: HTMLElement, testId: string): (string | null)[] => {
  const picker = within(form).getByTestId(testId).closest(".mantine-MultiSelect-root");
  if (picker === null) throw new Error(`${testId} is not a multi-select`);
  return [...picker.querySelectorAll(".mantine-Pill-label")].map((pill) => pill.textContent);
};

describe("RelationshipsPage opened from an Unlinked tables finding", () => {
  it("opens the relationship's detail in edit", async () => {
    render(<RelationshipsPage />, {
      initialEntries: ["/relationships?relationship=2&edit=1"],
    });
    const panel = await screen.findByTestId("relationships-split-panel");
    fireEvent.click(await within(panel).findByTestId("relationship-section-meaning"));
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
    expect(selectedColumns(form, "rel-form-source-column")).toEqual(["id"]);
    expect(within(form).getByTestId("rel-form-target-table")).toHaveValue("customers");
    expect(selectedColumns(form, "rel-form-target-column")).toEqual(["order_id"]);
    expect(within(form).getByTestId("rel-form-cardinality")).toHaveValue(
      i18n.t("addRelationshipForm.cardinalityOneToOne"),
    );
    await waitFor(() => expect(within(form).getByTestId("rel-form-same-entity")).toBeChecked());
  });

  it("shows every column of a composite key selected, and saves them in order", async () => {
    render(<RelationshipsPage />, {
      initialEntries: [
        "/relationships?add=same-entity&source=1&sourceColumn=id%2Cregion&target=9&targetColumn=order_id%2Cregion",
      ],
    });
    const form = await screen.findByTestId("add-relationship-form");
    expect(selectedColumns(form, "rel-form-source-column")).toEqual(["id", "region"]);
    expect(selectedColumns(form, "rel-form-target-column")).toEqual(["order_id", "region"]);
    expect(within(form).getByTestId("rel-form-cardinality")).toHaveValue(
      i18n.t("addRelationshipForm.cardinalityOneToOne"),
    );
    expect(within(form).getByTestId("rel-form-same-entity")).toBeChecked();

    // Still a field to focus and open with columns picked: another can be added.
    expect(within(form).getByTestId("rel-form-source-column")).toHaveAttribute(
      "data-type",
      "visible",
    );

    fireEvent.change(within(form).getByTestId("rel-form-id"), { target: { value: "both" } });
    fireEvent.click(screen.getByTestId("rel-form-save"));
    await waitFor(() =>
      expect(UPSERT).toHaveBeenCalledWith(
        expect.objectContaining({
          id: "both",
          sourceColumn: "id,region",
          targetColumn: "order_id,region",
          cardinality: "one-to-one",
          sameEntity: true,
        }),
        true,
      ),
    );
  });

  it("refuses keys of different lengths, saying why", async () => {
    UPSERT.mockClear();
    render(<RelationshipsPage />, {
      initialEntries: [
        "/relationships?add=same-entity&source=1&sourceColumn=id%2Cregion&target=9&targetColumn=order_id",
      ],
    });
    const form = await screen.findByTestId("add-relationship-form");
    expect(
      within(form).getByText(
        i18n.t("addRelationshipForm.columnsUnpaired", { source: 2, target: 1 }),
      ),
    ).toBeVisible();
    fireEvent.change(within(form).getByTestId("rel-form-id"), { target: { value: "both" } });
    expect(screen.getByTestId("rel-form-save")).toBeDisabled();
    fireEvent.click(screen.getByTestId("rel-form-save"));
    expect(UPSERT).not.toHaveBeenCalled();
  });

  const openEdit = async (id: number): Promise<HTMLElement> => {
    UPSERT.mockClear();
    render(<RelationshipsPage />, {
      initialEntries: [`/relationships?relationship=${id}&edit=1`],
    });
    const panel = await screen.findByTestId("relationships-split-panel");
    await screen.findByTestId("rel-edit-save");
    fireEvent.click(within(panel).getByTestId("relationship-section-join"));
    await within(panel).findByTestId("rel-edit-source-column");
    return panel;
  };
  const save = (): HTMLElement => screen.getByTestId("rel-edit-save");

  it("edits a composite key with every column selected, and saves them in order", async () => {
    const panel = await openEdit(3);
    expect(selectedColumns(panel, "rel-edit-source-column")).toEqual(["id", "region"]);
    expect(selectedColumns(panel, "rel-edit-target-column")).toEqual(["order_id", "region"]);
    fireEvent.click(save());
    await waitFor(() =>
      expect(UPSERT).toHaveBeenCalledWith(expect.objectContaining(COMPOSITE), expect.anything()),
    );
  });

  it("refuses keys of different lengths in the edit form too", async () => {
    const panel = await openEdit(3);
    fireEvent.keyDown(within(panel).getByTestId("rel-edit-target-column"), { key: "Backspace" });
    await waitFor(() =>
      expect(selectedColumns(panel, "rel-edit-target-column")).toEqual(["order_id"]),
    );
    expect(
      within(panel).getByText(
        i18n.t("addRelationshipForm.columnsUnpaired", { source: 2, target: 1 }),
      ),
    ).toBeVisible();
    expect(save()).toBeDisabled();
    fireEvent.click(save());
    expect(UPSERT).not.toHaveBeenCalled();
  });

  it("clears the columns picked from a table when another is picked", async () => {
    const panel = await openEdit(3);
    const [source] = within(panel).getAllByRole("textbox", {
      name: i18n.t("relationshipRow.tableLabel") as string,
    });
    fireEvent.click(source);
    const list = document.getElementById(source.getAttribute("aria-controls") ?? "");
    if (list === null) throw new Error("the table list is not open");
    fireEvent.click(within(list).getByRole("option", { name: "returns", hidden: true }));
    await waitFor(() => expect(selectedColumns(panel, "rel-edit-source-column")).toEqual([]));
  });

  // Each end of a junction-backed relationship pairs with its own junction key (REQ-1586).
  it("takes ends of different lengths through a junction", async () => {
    const panel = await openEdit(4);
    expect(selectedColumns(panel, "rel-edit-source-column")).toEqual(["id", "region"]);
    expect(selectedColumns(panel, "rel-edit-target-column")).toEqual(["id"]);
    expect(save()).toBeEnabled();
  });

  it("finds a relationship by its id", () => {
    const r = { ...rel(2, "returns", "customers"), id: "shelter-breed-to-pets" };
    expect(
      relationshipRowTexts(r as unknown as Relationship, i18n.t.bind(i18n), {}, false),
    ).toContain("shelter-breed-to-pets");
  });
});
