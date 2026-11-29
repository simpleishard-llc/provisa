// Copyright (c) 2026 Kenneth Stott
// Canary: 73e1a366-d945-41e3-b1d8-cbcefeb7d1f0
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-627, REQ-194: a table's root_fields setting (the custom root fields a Hasura import kept) is
// edited in the table form, like every setting. A name that is not a GraphQL name, or one name
// for both root fields, is shown as an error and blocks the save; the save carries the set.

import { useEffect, useState } from "react";
import { describe, expect, it } from "vitest";
import { fireEvent, renderInForm, screen } from "../../../test-utils/render";
import { TableIdentitySection } from "../TableIdentitySection";
import { draftFromRegistration } from "../draftTable";
import { buildTableUpdateInput } from "../helpers";
import { rootFieldsValid } from "../rootFields";
import type { RegisteredTable } from "../../../types/admin";
import i18n from "../../../i18n";

const t = i18n.getFixedT("en");

const imported: RegisteredTable = {
  ...draftFromRegistration({
    input: {
      sourceId: "outfitters",
      domainId: "store",
      schemaName: "public",
      tableName: "products",
    },
    pagination: null,
    pagingKind: null,
    pagingCeilingRows: null,
    rowRules: [],
  }),
  alias: "catalog",
  rootFields: { selectByPk: "catalog_item", selectAggregate: null },
};

// The table as the form last set it.
const seen: { table: RegisteredTable } = { table: imported };

function Harness() {
  const [table, setTable] = useState<RegisteredTable | null>(imported);
  useEffect(() => {
    seen.table = table as RegisteredTable;
  }, [table]);
  return (
    <TableIdentitySection
      editingTable={table as RegisteredTable}
      setEditingTable={setTable}
      isView={false}
      domainChoices={["store"]}
      relationships={[]}
    />
  );
}

const byPk = () =>
  screen.getByRole("textbox", { name: t("tableEditForm.rootFieldSelectByPkLabel") });
const aggregate = () =>
  screen.getByRole("textbox", { name: t("tableEditForm.rootFieldSelectAggregateLabel") });

describe("the table form's root fields (REQ-627)", () => {
  it("shows the root fields the table has", () => {
    renderInForm(<Harness />);
    expect(byPk()).toHaveValue("catalog_item");
    expect(aggregate()).toHaveValue("");
  });

  it("edits a root field, and the save carries the whole set", () => {
    renderInForm(<Harness />);
    fireEvent.change(aggregate(), { target: { value: "catalog_stats" } });
    expect(seen.table.rootFields).toEqual({
      selectByPk: "catalog_item",
      selectAggregate: "catalog_stats",
    });
    expect(buildTableUpdateInput(seen.table).rootFields).toEqual({
      selectByPk: "catalog_item",
      selectAggregate: "catalog_stats",
    });
    expect(rootFieldsValid(seen.table.rootFields)).toBe(true);
  });

  it("a root field emptied is none set", () => {
    renderInForm(<Harness />);
    fireEvent.change(byPk(), { target: { value: "" } });
    expect(seen.table.rootFields.selectByPk).toBeNull();
    expect(buildTableUpdateInput(seen.table).rootFields).toEqual({
      selectByPk: null,
      selectAggregate: null,
    });
  });

  it.each(["1catalog", "catalog-item", "__catalog", "catalog item"])(
    "refuses %j, which is not a GraphQL name",
    (name) => {
      renderInForm(<Harness />);
      fireEvent.change(byPk(), { target: { value: name } });
      expect(screen.getByText(t("tableEditForm.rootFieldInvalid"))).toBeInTheDocument();
      expect(rootFieldsValid(seen.table.rootFields)).toBe(false);
    },
  );

  it("refuses one name for both root fields", () => {
    renderInForm(<Harness />);
    fireEvent.change(aggregate(), { target: { value: "catalog_item" } });
    expect(screen.getAllByText(t("tableEditForm.rootFieldSameName"))).toHaveLength(2);
    expect(rootFieldsValid(seen.table.rootFields)).toBe(false);
  });
});
