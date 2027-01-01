// Copyright (c) 2026 Kenneth Stott
// Canary: 6b0f83c2-e5a9-4d17-9c46-2a7d1f90b8e3
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2371: a suggested MDM mapping as GET /admin/discover/runs/{id}/mdm-mappings answers it, with
// one system read one way, one whose keys fit two tables and one no registered table holds. Used by
// the component's tests and by the e2e render.

import type { MdmPreview, MdmSuggestion } from "../../../api/admin";

const rule = (table_id: number, value: string) => ({
  column: "system_key",
  where: [{ column: "system", value }],
  prefix: "",
  separator: null,
  order: [0],
  zeros: false,
  table_id,
});

export const SQL_ONE =
  'SELECT\n  \'customer\' AS "entity",\n  CAST(x."master_id" AS TEXT) AS "master_id",\n  \'salesforce\' AS "source"\nFROM "mdm"."xref" AS x\nWHERE\n  CAST(x."system" AS TEXT) = \'salesforce\'';
export const SQL_BOTH = `${SQL_ONE}\nUNION ALL\nSELECT 'customer', 'stripe'`;

export const PREVIEW_ONE: MdmPreview = {
  lines: [
    {
      source: "salesforce",
      table: "accounts",
      rows: 40,
      found: 38,
      refused: [{ reason: "unknown_key", rows: 2, samples: ["001Hs00001", "001Hs00009"] }],
    },
  ],
  uncovered: [
    { location: "jira", rows: 31, samples: ["G1", "G9"] },
    { location: "stripe", rows: 40, samples: ["G1"] },
  ],
  other_entities: [],
};

export const PREVIEW_BOTH: MdmPreview = {
  lines: [
    ...PREVIEW_ONE.lines,
    { source: "stripe", table: "customers", rows: 40, found: 40, refused: [] },
  ],
  uncovered: [PREVIEW_ONE.uncovered[0]],
  other_entities: [],
};

export const SUGGESTION: MdmSuggestion = {
  table: "mdm.xref",
  domain_id: "mdm",
  name: "xref_mdm_mapping",
  mapping: {
    table_id: 9,
    entity: "customer",
    master: "master_id",
    by_column: false,
    locations: ["system"],
    rules: [rule(1, "salesforce")],
  },
  places: [
    {
      column: "system_key",
      where: [["system", "salesforce"]],
      prefix: "",
      rows: 40,
      example: "001Hs00000",
      options: [
        {
          rule: rule(1, "salesforce"),
          table: "salesforce.accounts",
          found: 38,
          of: 40,
          agree: 36,
          compared: 38,
          reads: [["id", "001Hs00000"]],
        },
      ],
    },
    {
      column: "system_key",
      where: [["system", "stripe"]],
      prefix: "",
      rows: 40,
      example: "cus_Q1",
      options: [
        {
          rule: rule(2, "stripe"),
          table: "stripe.customers",
          found: 40,
          of: 40,
          agree: 36,
          compared: 38,
          reads: [["id", "cus_Q1"]],
        },
        {
          rule: rule(3, "stripe"),
          table: "billing.payers",
          found: 40,
          of: 40,
          agree: 35,
          compared: 38,
          reads: [["payer_ref", "cus_Q1"]],
        },
      ],
    },
  ],
  checks: {
    tables: ["salesforce.accounts", "stripe.customers"],
    once: 1,
    agreeing: 36,
    compared: 38,
    pairs: [
      ["Larkspur Labs", "Larkspur Foods", false],
      ["Northwind", "Northwind Ltd", true],
    ],
  },
  sql: SQL_ONE,
  preview: PREVIEW_ONE,
};
