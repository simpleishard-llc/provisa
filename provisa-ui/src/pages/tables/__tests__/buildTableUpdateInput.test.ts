// Copyright (c) 2026 Kenneth Stott
// Canary: bca13eff-ded7-4304-bbce-650271346105
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

/** REQ-1320, REQ-1361: the table and view editors' save. updateTable keeps what a save leaves out,
 * so what the form empties is sent, and what it has no control for is not. */

import { describe, expect, it } from "vitest";
import type { RegisteredTable } from "../../../types/admin";
import { draftFromRegistration } from "../draftTable";
import { buildTableUpdateInput } from "../helpers";

const MODELED: RegisteredTable = {
  ...draftFromRegistration({
    input: {
      sourceId: "__derived__",
      domainId: "sales",
      schemaName: "views",
      tableName: "orders_fact",
      columns: [{ name: "id" }],
    },
    pagination: null,
    pagingKind: null,
    pagingCeilingRows: null,
    rowRules: [],
  }),
  modelingRole: "fact",
};

/** What the save puts on the wire: an undefined field is left out of it. */
const sent = (table: RegisteredTable) =>
  JSON.parse(JSON.stringify(buildTableUpdateInput(table))) as Record<string, unknown> & {
    columns: Record<string, unknown>[];
  };

describe("buildTableUpdateInput", () => {
  it("never sends a table's modeling role or history as empty, so the save keeps them", () => {
    const input = sent(MODELED);
    expect(input).not.toHaveProperty("modelingRole");
    expect(input).not.toHaveProperty("modelingHistory");
  });

  it("sends what the form empties as null or false, so the save clears it", () => {
    const input = sent({ ...MODELED, alias: "", description: "", viewSql: null });
    expect(input).toMatchObject({ alias: null, description: null, viewSql: null });
    expect(input.columns[0]).toMatchObject({
      alias: null,
      description: null,
      path: null,
      nativeFilterType: null,
      nativeFilterRequired: null,
      requiredBySteward: false,
      embedding: false,
      embeddingModel: null,
      isPrimaryKey: false,
      isForeignKey: false,
      isAlternateKey: false,
      fake: null,
      fakeStable: false,
      syntheticRule: null,
    });
  });

  it("leaves out a definition the caller is not shown, so the save keeps it (REQ-2426)", () => {
    const withheld = "This view reads data outside your access, so its definition is not shown to you.";
    expect(sent({ ...MODELED, viewSql: null, viewSqlWithheld: withheld })).not.toHaveProperty(
      "viewSql",
    );
    expect(sent({ ...MODELED, viewSql: "SELECT 1", viewSqlWithheld: null })).toMatchObject({
      viewSql: "SELECT 1",
    });
  });

  it("sends the role a live Kafka output publishes as (REQ-286)", () => {
    const input = sent({
      ...MODELED,
      live: {
        queryId: "q",
        watermarkColumn: "id",
        pollInterval: 10,
        strategy: "poll",
        kafka: null,
        outputs: [
          { type: "kafka", topic: "t", keyColumn: null, bootstrapServers: "b", role: "analyst" },
        ],
      },
    });
    expect(input.live).toMatchObject({ outputs: [{ topic: "t", role: "analyst" }] });
  });
});
