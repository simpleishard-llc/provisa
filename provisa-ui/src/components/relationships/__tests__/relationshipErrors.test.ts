// Copyright (c) 2026 Kenneth Stott
// Canary: a57d3a32-722d-4a10-89b5-3fb26c07a6bf
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2366: what Save would refuse of a relationship's edit form, as far as the form can tell,
// counted on the section that holds each field.

import { describe, expect, it } from "vitest";
import type { ListedTable } from "../../../types/admin";
import { refusedFields, sectionErrors } from "../relationshipErrors";
import { EMPTY_FORM, type RelForm } from "../relationship-types";

const form: RelForm = {
  ...EMPTY_FORM,
  id: "orders-customers",
  originalId: "orders-customers",
  sourceTableId: "orders",
  sourceColumn: "customer_id",
  targetTableId: "customers",
  targetColumn: "id",
};
const table = (tableName: string, columns: [string, string][]) =>
  ({
    alias: null,
    tableName,
    columns: columns.map(([columnName, dataType]) => ({ columnName, dataType, subtype: null })),
  }) as unknown as ListedTable;
const TABLES = [
  table("orders", [["customer_id", "bigint"]]),
  table("customers", [
    ["id", "numeric"],
    ["region", "varchar"],
  ]),
];
const refused = (over: Partial<RelForm>) => [...refusedFields({ ...form, ...over })];

describe("what Save would refuse of a relationship's form", () => {
  it("is nothing of a form that joins two tables", () => {
    expect(refused({})).toEqual([]);
    expect(sectionErrors(form, [])).toEqual({ overview: 0, join: 0, names: 0, meaning: 0 });
  });

  it("is each end not named", () => {
    expect(refused({ sourceTableId: "", sourceColumn: "" })).toEqual([
      "sourceTable",
      "sourceColumn",
    ]);
    expect(refused({ targetTableId: "", targetColumn: "" })).toEqual([
      "targetTable",
      "targetColumn",
    ]);
    expect(refused({ targetType: "function", targetTableId: "", targetColumn: "" })).toEqual([
      "targetFunction",
    ]);
  });

  it("is keys that do not pair, each end with its junction's where there is one", () => {
    expect(refused({ targetColumn: "id,region" })).toEqual(["keysUnpaired"]);
    const via = { viaTable: "links", viaSourceColumn: "order_id", viaTargetColumn: "customer_id" };
    expect(refused(via)).toEqual([]);
    expect(refused({ ...via, targetColumn: "id,region" })).toEqual(["viaTargetColumn"]);
    expect(refused({ ...via, viaSourceColumn: "" })).toEqual(["viaSourceColumn"]);
  });

  it("is a hierarchical one-to-one, which has no parent end", () => {
    const hierarchical = { relationKind: "hierarchical" as const };
    expect(refused(hierarchical)).toEqual([]);
    expect(refused({ ...hierarchical, cardinality: "one-to-one" })).toEqual(["relationKind"]);
  });

  it("is the same entity on anything but a direct one-to-one", () => {
    const same = { sameEntity: true, cardinality: "one-to-one" };
    const via = { viaTable: "links", viaSourceColumn: "a", viaTargetColumn: "b" };
    expect(refused(same)).toEqual([]);
    expect(refused({ ...same, cardinality: "many-to-one" })).toEqual(["sameEntityCardinality"]);
    expect(refused({ ...same, ...via })).toEqual(["sameEntityDirect"]);
    expect(refused({ ...same, targetType: "function", targetFunctionName: "f" })).toEqual([
      "sameEntityDirect",
    ]);
  });

  it("is counted on its section, a key column with no size among them (REQ-826)", () => {
    expect(sectionErrors(form, TABLES).join).toBe(1);
    const sized = { ...form, keySizes: { customers: { id: "numeric(10,0)" } } };
    expect(sectionErrors(sized, TABLES).join).toBe(0);
    expect(
      sectionErrors({ ...sized, sourceTableId: "", sourceColumn: "", sameEntity: true }, TABLES),
    ).toEqual({ overview: 0, join: 2, names: 0, meaning: 1 });
  });
});
