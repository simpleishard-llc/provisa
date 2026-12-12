// Copyright (c) 2026 Kenneth Stott
// Canary: 52e17ee0-318a-4217-9bab-8e7bc59ed281
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// Requirements: REQ-1969, REQ-1484
import { describe, expect, it } from "vitest";
import { advisoryOnly, consequencesOf } from "../saveConsequences";

describe("consequencesOf (REQ-1969)", () => {
  it("reads each affected object, what becomes of it, and the confirmation", () => {
    expect(
      consequencesOf({
        success: false,
        message: "asks",
        code: "schema.save_needs_confirmation",
        params: {
          table: "orders",
          confirmation: "abc",
          columns: {
            customer_id: [
              {
                kind: "relationship",
                id: "r1",
                name: "r1",
                label: "orders -> customers",
                via: ["relationships.source_column"],
                outcome: "flagged for review",
              },
            ],
          },
        },
      }),
    ).toEqual({
      confirmation: "abc",
      affected: [
        {
          columnName: "customer_id",
          dependents: [
            {
              kind: "relationship",
              name: "orders -> customers",
              detail: "flagged for review",
              breaksOn: "remove",
            },
          ],
        },
      ],
    });
  });

  it("is null for a saved table and for a refusal", () => {
    expect(consequencesOf({ success: true, message: "" })).toBeNull();
    expect(
      consequencesOf({ success: false, message: "", code: "schema.column_has_dependents" }),
    ).toBeNull();
  });
});

describe("advisoryOnly (REQ-1484)", () => {
  it("leaves out the relationships the save itself asks about, and a column with nothing else", () => {
    const tag = { kind: "tag", name: "pii", detail: "column tag", breaksOn: "remove" };
    const join = { kind: "relationship", name: "r1", detail: "join column", breaksOn: "remove" };
    expect(
      advisoryOnly([
        { columnName: "a", dependents: [join, tag] },
        { columnName: "b", dependents: [join] },
      ]),
    ).toEqual([{ columnName: "a", dependents: [tag] }]);
  });
});
