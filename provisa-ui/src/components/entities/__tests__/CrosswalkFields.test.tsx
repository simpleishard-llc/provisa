// Copyright (c) 2026 SimpleIsHard LLC
// Canary: 48cc2a89-3ecb-422e-8369-e255de21b621
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2281 (amended 2026-12-20, THE MDM ADAPTER IS BACK IN SCOPE, THE WIZARD STAYS DEFERRED): the
// edit form's cross-reference adapters, declared directly. The pickers offer the readable,
// published tables of business domains, none withdrawn or parameterized; the column pickers only
// the cross-reference table's columns; a mapping's key columns only its table's key columns, in
// the order picked, with a separator for a composite key. A held adapter is sent back as stored,
// an added one by its addresses; one in a domain the editor cannot read is kept, unnamed.

import { describe, it, expect, vi } from "vitest";
import userEvent from "@testing-library/user-event";
import { screen, within } from "@testing-library/react";
import { renderInForm as render } from "../../../test-utils/render";
import { FormLayout } from "../../form/FormLayout";
import { CrosswalkFields } from "../CrosswalkFields";
import { crosswalkInput, type CrosswalkDraft } from "../crosswalks";

const column = (columnName: string, isPrimaryKey = false) => ({
  columnName,
  dataType: "varchar",
  isPrimaryKey,
});

vi.mock("../../../hooks/useAdminQueries", () => ({
  useTables: () => ({
    tables: [
      {
        id: 3,
        domainId: "mdm",
        tableName: "c_party_xref",
        withdrawn: false,
        columns: [
          column("rowid_object"),
          column("rowid_system"),
          column("pkey_src_object"),
          column("src_table"),
        ],
      },
      {
        id: 5,
        domainId: "crm",
        tableName: "customers",
        withdrawn: false,
        columns: [column("id", true), column("name")],
      },
      {
        id: 6,
        domainId: "erp",
        tableName: "suppliers",
        withdrawn: false,
        columns: [column("region", true), column("num", true), column("label")],
      },
      // Served by its alias, as its two columns that have one are.
      {
        id: 9,
        domainId: "mdm",
        tableName: "c_org_xref",
        alias: "org_links",
        withdrawn: false,
        columns: [
          { ...column("rowid_object", true), alias: "golden_id" },
          { ...column("rowid_system"), alias: "system" },
          column("pkey"),
        ],
      },
      {
        id: 7,
        domainId: "crm",
        tableName: "gone",
        withdrawn: true,
        columns: [column("old")],
      },
      {
        id: 8,
        domainId: "crm",
        tableName: "by_name",
        withdrawn: false,
        columns: [
          column("id", true),
          { ...column("_nf_name"), nativeFilterType: "path_param", nativeFilterRequired: false },
        ],
      },
    ],
    loading: false,
    refetch: vi.fn(),
  }),
}));

const HELD: CrosswalkDraft = {
  table_id: 3,
  golden_column: "rowid_object",
  system_column: "rowid_system",
  source_table_column: null,
  key_column: "pkey_src_object",
  hidden: false,
  table: "mdm.c_party_xref",
  mappings: [
    {
      system: "CRM",
      source_table: null,
      table_id: 5,
      separator: null,
      columns: ["id"],
      table: "crm.customers",
    },
  ],
  shown: {
    table: "mdm.c_party_xref",
    golden_column: "rowid_object",
    system_column: "rowid_system",
    key_column: "pkey_src_object",
    mappings: [{ system: "CRM", source_table: null, table: "crm.customers" }],
  },
};
const HIDDEN: CrosswalkDraft = {
  table_id: 9,
  golden_column: "g",
  system_column: "s",
  source_table_column: null,
  key_column: "k",
  hidden: true,
  mappings: [{ system: "X", source_table: null, table_id: 10, separator: null, columns: ["id"] }],
};

function renderFields(crosswalks: CrosswalkDraft[], onChange = vi.fn()) {
  render(
    <FormLayout>
      <CrosswalkFields crosswalks={crosswalks} onChange={onChange} />
    </FormLayout>,
  );
  return onChange;
}

type User = ReturnType<typeof userEvent.setup>;

async function listbox(user: User, input: HTMLElement) {
  await user.click(input);
  const id = input.getAttribute("aria-controls");
  return within(document.getElementById(id ?? "") as HTMLElement);
}

const options = async (user: User, testId: string) =>
  (await listbox(user, screen.getByTestId(testId)))
    .getAllByRole("option", { hidden: true })
    .map((o) => o.textContent);

async function choose(user: User, input: HTMLElement, name: string) {
  await user.click((await listbox(user, input)).getByRole("option", { name, hidden: true }));
}

const pick = async (user: User, testId: string, name: string) =>
  choose(user, screen.getByTestId(testId), name);

describe("CrosswalkFields", () => {
  it("shows each held adapter, one it cannot read unnamed, and removes one", async () => {
    const user = userEvent.setup();
    const onChange = renderFields([HELD, HIDDEN]);
    const held = screen.getByTestId("entity-edit-crosswalk-0");
    expect(held.textContent).toContain("mdm.c_party_xref");
    expect(held.textContent).toContain("golden id rowid_object");
    expect(held.textContent).toContain("CRM to crm.customers");
    expect(screen.getByTestId("entity-edit-crosswalk-1").textContent).toContain(
      "A cross-reference table in a domain you cannot read",
    );
    await user.click(screen.getByTestId("entity-edit-crosswalk-remove-0"));
    expect(onChange).toHaveBeenCalledWith([HIDDEN]);
  });

  it("says there are none when there are none", () => {
    renderFields([]);
    expect(screen.getByText("No cross-reference tables.")).toBeInTheDocument();
  });

  it("offers no withdrawn or parameterized table", async () => {
    const user = userEvent.setup();
    renderFields([]);
    expect(await options(user, "entity-edit-crosswalk-table")).toEqual([
      "crm.customers",
      "erp.suppliers",
      "mdm.c_party_xref",
      "mdm.org_links",
    ]);
  });

  it("shows tables and columns by the names SQL serves them by, and sends their addresses", async () => {
    const user = userEvent.setup();
    const added = {
      added: true as const,
      table: "mdm.c_org_xref",
      golden_column: "rowid_object",
      system_column: "rowid_system",
      source_table_column: null,
      key_column: "pkey",
      mappings: [
        {
          system: "MDM",
          source_table: null,
          table: "mdm.c_org_xref",
          separator: null,
          columns: ["rowid_object"],
        },
      ],
    };
    const onChange = renderFields([added]);
    expect(screen.getByTestId("entity-edit-crosswalk-0").textContent).toContain(
      "mdm.org_links golden id golden_id, system system, key pkey: MDM to mdm.org_links",
    );
    await pick(user, "entity-edit-crosswalk-table", "mdm.org_links");
    expect(await options(user, "entity-edit-crosswalk-golden")).toEqual([
      "golden_id",
      "system",
      "pkey",
    ]);
    await pick(user, "entity-edit-crosswalk-golden", "golden_id");
    await pick(user, "entity-edit-crosswalk-system", "system");
    await pick(user, "entity-edit-crosswalk-key", "pkey");
    await user.type(screen.getByTestId("entity-edit-crosswalk-mapping-system"), "MDM");
    await pick(user, "entity-edit-crosswalk-mapping-table", "mdm.org_links");
    await choose(
      user,
      screen.getByRole("combobox", { name: "Key columns, in order" }),
      "golden_id",
    );
    await user.click(screen.getByTestId("entity-edit-crosswalk-mapping-add"));
    expect(screen.getByTestId("entity-edit-crosswalk-mapping-0").textContent).toContain(
      "MDM to mdm.org_links (golden_id)",
    );
    await user.click(screen.getByTestId("entity-edit-crosswalk-add"));
    expect(onChange).toHaveBeenCalledWith([added, added]);
  });

  it("adds an adapter with a decoded composite key, and sends it by its addresses", async () => {
    const user = userEvent.setup();
    const onChange = renderFields([HELD]);
    expect(screen.getByTestId("entity-edit-crosswalk-add")).toBeDisabled();
    await pick(user, "entity-edit-crosswalk-table", "mdm.c_party_xref");
    expect(await options(user, "entity-edit-crosswalk-golden")).toEqual([
      "rowid_object",
      "rowid_system",
      "pkey_src_object",
      "src_table",
    ]);
    await pick(user, "entity-edit-crosswalk-golden", "rowid_object");
    await pick(user, "entity-edit-crosswalk-system", "rowid_system");
    await pick(user, "entity-edit-crosswalk-key", "pkey_src_object");
    // No mapping yet: nothing to add.
    expect(screen.getByTestId("entity-edit-crosswalk-add")).toBeDisabled();
    await user.type(screen.getByTestId("entity-edit-crosswalk-mapping-system"), "ERP");
    await pick(user, "entity-edit-crosswalk-mapping-table", "erp.suppliers");
    const keys = screen.getByRole("combobox", { name: "Key columns, in order" });
    // Only the mapped table's key columns, picked in the order their pieces appear.
    await choose(user, keys, "num");
    await choose(user, keys, "region");
    await user.type(screen.getByTestId("entity-edit-crosswalk-mapping-separator"), "|");
    await user.click(screen.getByTestId("entity-edit-crosswalk-mapping-add"));
    expect(screen.getByTestId("entity-edit-crosswalk-mapping-0").textContent).toContain(
      "ERP to erp.suppliers",
    );
    await user.click(screen.getByTestId("entity-edit-crosswalk-add"));
    const next = onChange.mock.calls.at(-1)?.[0] as CrosswalkDraft[];
    expect(next.map(crosswalkInput)).toEqual([
      {
        table_id: 3,
        golden_column: "rowid_object",
        system_column: "rowid_system",
        source_table_column: null,
        key_column: "pkey_src_object",
        mappings: [
          { system: "CRM", source_table: null, table_id: 5, separator: null, columns: ["id"] },
        ],
      },
      {
        table: "mdm.c_party_xref",
        golden_column: "rowid_object",
        system_column: "rowid_system",
        source_table_column: null,
        key_column: "pkey_src_object",
        mappings: [
          {
            system: "ERP",
            source_table: null,
            table: "erp.suppliers",
            separator: "|",
            columns: ["num", "region"],
          },
        ],
      },
    ]);
  });

  it("asks a mapping's source-table value only when the adapter has a source-table column", async () => {
    const user = userEvent.setup();
    const onChange = renderFields([]);
    await pick(user, "entity-edit-crosswalk-table", "mdm.c_party_xref");
    expect(screen.queryByTestId("entity-edit-crosswalk-mapping-source-table")).toBeNull();
    await pick(user, "entity-edit-crosswalk-golden", "rowid_object");
    await pick(user, "entity-edit-crosswalk-system", "rowid_system");
    await pick(user, "entity-edit-crosswalk-source-table", "src_table");
    await pick(user, "entity-edit-crosswalk-key", "pkey_src_object");
    await user.type(screen.getByTestId("entity-edit-crosswalk-mapping-system"), "CRM");
    await pick(user, "entity-edit-crosswalk-mapping-table", "crm.customers");
    expect(screen.getByTestId("entity-edit-crosswalk-mapping-add")).toBeDisabled();
    await user.type(screen.getByTestId("entity-edit-crosswalk-mapping-source-table"), "C_CUST");
    await user.click(screen.getByTestId("entity-edit-crosswalk-mapping-add"));
    await user.click(screen.getByTestId("entity-edit-crosswalk-add"));
    const [added] = onChange.mock.calls.at(-1)?.[0] as CrosswalkDraft[];
    expect(crosswalkInput(added)).toMatchObject({
      source_table_column: "src_table",
      mappings: [{ system: "CRM", source_table: "C_CUST", table: "crm.customers", columns: null }],
    });
  });
});
