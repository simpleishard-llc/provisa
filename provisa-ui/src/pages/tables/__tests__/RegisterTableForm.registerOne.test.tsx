// Copyright (c) 2026 Kenneth Stott
// Canary: d4a9c1e7-25b8-4f3e-8c60-7e1b9a2f5d13
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2234 (EDITORS FIRST): a table that cannot be picked in the Tables field -- it needs input,
// or its source needs a Cache TTL for each table -- is registered on its own by a Register action
// beside its option in the picker's list: it is handed over as it will be registered, with discovery's defaults, and opened in
// the table's detail panel in edit, where what is missing is given; its Save registers it, live.

import { beforeEach, describe, expect, it, vi } from "vitest";
import userEvent from "@testing-library/user-event";
import { render, screen, waitFor } from "../../../test-utils/render";
import type { ColumnMetadata } from "../../../api/admin";

vi.mock("../../../context/DomainFilterContext", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../context/DomainFilterContext")>()),
  useDomainFilter: () => ({ ensureDomainChecked: vi.fn() }),
}));

vi.mock("../../../hooks/useAdminQueries", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../hooks/useAdminQueries")>()),
  useAvailableSchemas: () => ({ schemas: ["public"], loading: false }),
  useAvailableTables: () => ({
    tables: [
      { name: "orders", comment: "Every order", pagingKind: null, pagination: null },
      { name: "events", comment: null, columnsDeclared: true },
      { name: "blobs", comment: "Raw payloads" },
      { name: "invoices", comment: null },
    ],
    loading: false,
  }),
}));

// The kind's facts: whether a table of it lands (and so needs a Cache TTL its source lacks).
const kind = { tables_land: false };
vi.mock("../../sources/sourceKind", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../sources/sourceKind")>()),
  useSourceKind: () => kind,
  useSourceTablesLand: () => kind.tables_land,
}));

const COLUMNS: Record<string, ColumnMetadata[]> = {
  orders: [
    { name: "id", dataType: "integer", comment: null, nativeFilterType: null, isPrimaryKey: true },
  ],
  events: [],
  blobs: [
    { name: "id", dataType: "integer", comment: null, nativeFilterType: null, isPrimaryKey: true },
    { name: "payload", dataType: "", comment: null, nativeFilterType: null, isPrimaryKey: false },
  ],
};

const readColumns = vi.fn();
vi.mock("../../../hooks/useAvailableColumnsMetadataLazy", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../hooks/useAvailableColumnsMetadataLazy")>()),
  useReadColumns: () => readColumns,
}));

const registerTables = vi.fn();
vi.mock("../../../hooks/useTableQueries", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../hooks/useTableQueries")>()),
  useRegisterTables: () => ({ registerTables, loading: false }),
}));

vi.mock("../../../api/admin", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../api/admin")>()),
  fetchTableUniqueConstraints: vi.fn().mockResolvedValue([]),
}));

// The table's class term reads the meta domain as the user: its own tests (termGrounding) hold it.
vi.mock("../TableClassTerm", () => ({ TableClassTerm: () => <span>class term</span> }));

const { RegisterTableForm } = await import("../RegisterTableForm");
const { TableEditForm } = await import("../TableEditForm");
const { draftFromRegistration, UNREGISTERED_ID } = await import("../draftTable");
const { registrationInput } = await import("../useCreateTable");

beforeEach(() => {
  kind.tables_land = false;
  readColumns.mockReset().mockImplementation(async (_s: string, _schema: string, table: string) => {
    if (table === "invoices") throw new Error("permission denied for table invoices");
    return COLUMNS[table];
  });
  registerTables.mockReset();
});

function renderForm(
  over: {
    source?: Record<string, unknown>;
    registered?: string[];
    domains?: string[];
    domainsEnabled?: boolean;
  } = {},
) {
  const onContinue = vi.fn();
  const setError = vi.fn();
  render(
    <RegisterTableForm
      sources={[{ id: "pg", type: "mysql", allowedDomains: [], ...over.source } as never]}
      domainHints={over.domains ?? ["sales"]}
      domainAccess={["*"]}
      checkedDomains={new Set<string>()}
      domainsEnabled={over.domainsEnabled ?? true}
      tables={(over.registered ?? []).map(
        (name, i) => ({ id: i + 1, sourceId: "pg", tableName: name, columns: [] }) as never,
      )}
      roles={[{ id: "admin" } as never, { id: "analyst" } as never]}
      suggestTableAlias={vi.fn(async (name: string) => `${name}_v`)}
      onContinue={onContinue}
      onCancel={() => {}}
      onProductsRegistered={vi.fn()}
      onRegisteredMany={vi.fn()}
      setError={setError}
      initialSourceId="pg"
    />,
  );
  return { onContinue, setError };
}

const action = (name: string) => screen.queryByTestId(`option-action-${name}`);
const held = (name: string) =>
  screen
    .getByRole("option", { name: new RegExp(`^${name}`), hidden: true })
    .hasAttribute("data-combobox-disabled");

// The Tables field's list open, every offered table read: the last one's answer is in.
async function listed() {
  const field = () => screen.getByRole("combobox", { name: "Tables" });
  await waitFor(() => expect(field()).not.toBeDisabled());
  await userEvent.click(field());
  await waitFor(() => expect(readColumns.mock.calls.map((c) => c[2])).toContain("invoices"));
  await waitFor(() => expect(action("blobs")).not.toBeNull());
}

describe("Register beside a table that cannot be picked in the Tables field", () => {
  it("is offered on each table that needs input, and on no other", async () => {
    renderForm({ registered: ["orders"] });
    await listed();
    expect(action("blobs")).toHaveTextContent("Register");
    expect(action("events")).not.toBeNull();
    // Registered already (not offered); or its columns could not be read, so nothing is known
    // to register.
    expect(action("orders")).toBeNull();
    await waitFor(() => expect(held("invoices")).toBe(true));
    expect(action("invoices")).toBeNull();
  });

  it("is not offered on a table that can be picked", async () => {
    renderForm();
    await listed();
    await waitFor(() => expect(held("orders")).toBe(false));
    expect(action("orders")).toBeNull();
  });

  it("hands the table over as it will be registered, with discovery's defaults", async () => {
    const { onContinue } = renderForm();
    await listed();
    await userEvent.click(action("blobs") as HTMLElement);
    await waitFor(() => expect(onContinue).toHaveBeenCalledTimes(1));
    expect(registerTables).not.toHaveBeenCalled();
    const registration = onContinue.mock.calls[0][0];
    expect(registration.input).toMatchObject({
      sourceId: "pg",
      domainId: "sales",
      schemaName: "public",
      tableName: "blobs",
      alias: "blobs_v",
      description: "Raw payloads",
      discover: false,
    });
    // The column discovery could not type is handed over untyped: the editor asks its type.
    expect(
      (registration.input.columns as { name: string; dataType: string }[]).map((c) => [
        c.name,
        c.dataType,
      ]),
    ).toEqual([
      ["id", "integer"],
      ["payload", ""],
    ]);
  });

  it("opens it in the table's editor, where Save registers it live", async () => {
    const { onContinue } = renderForm();
    await listed();
    await userEvent.click(action("blobs") as HTMLElement);
    await waitFor(() => expect(onContinue).toHaveBeenCalledTimes(1));
    const registration = onContinue.mock.calls[0][0];
    // TablesPage's startCreating: the table as it will be registered, in its edit form.
    const draft = draftFromRegistration(registration);
    expect(draft).toMatchObject({ id: UNREGISTERED_ID, tableName: "blobs" });
    document.body.innerHTML = "";
    render(
      <TableEditForm
        relationships={[]}
        section="identity"
        onSectionChange={vi.fn()}
        savedProfilerId={null}
        domainChoices={[]}
        editingTable={draft}
        savedTable={null}
        setEditingTable={vi.fn()}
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
      />,
    );
    expect(screen.getByTestId("table-edit-table")).toHaveValue("blobs");
    expect(screen.getByTestId("table-edit-save")).toBeInTheDocument();
    const input = registrationInput(draft, registration, null);
    expect(input).toMatchObject({ tableName: "blobs" });
    // REQ-1921: a registration is live; the input carries no draft setting.
    expect(input).not.toHaveProperty("draft");
  });

  it("says why, and offers Register, on every table when its source needs a Cache TTL for each", async () => {
    kind.tables_land = true;
    const { onContinue } = renderForm({ source: { changeSignal: "ttl", cacheTtl: null } });
    await listed();
    await waitFor(() => expect(action("orders")).not.toBeNull());
    expect(held("orders")).toBe(true);
    await userEvent.hover(screen.getByTestId("option-not-held-orders"));
    await waitFor(() =>
      expect(
        screen.getAllByRole("tooltip", { hidden: true }).map((tip) => tip.textContent),
      ).toContain(
        "Needs input: its source needs a Cache TTL for each table. Register it on its own.",
      ),
    );
    await userEvent.click(action("orders") as HTMLElement);
    await waitFor(() => expect(onContinue).toHaveBeenCalledTimes(1));
    expect(onContinue.mock.calls[0][0].input.tableName).toBe("orders");
  });
});

// Issue #435, REQ-2400: with domains off the table is handed over with no domain asked; the server
// places it in the default domain.
describe("Register beside a table, with domains off", () => {
  it("hands the table over with no domain asked", async () => {
    const { onContinue, setError } = renderForm({ domains: [], domainsEnabled: false });
    await listed();
    expect(screen.queryByTestId("register-table-domain-select")).toBeNull();
    await userEvent.click(action("blobs") as HTMLElement);
    await waitFor(() => expect(onContinue).toHaveBeenCalledTimes(1));
    expect(onContinue.mock.calls[0][0].input).toMatchObject({
      sourceId: "pg",
      domainId: "",
      tableName: "blobs",
    });
    expect(setError).not.toHaveBeenCalledWith("Choose the domain the tables are registered in.");
  });
});
