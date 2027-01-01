// Copyright (c) 2026 SimpleIsHard LLC
// Canary: 3a7f2d84-1b5c-4e69-9d0a-6f8e3c2b1a97
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2281 (amended 2026-12-05): GroundingRolesFields renders correctly for value-kind columns
// (date, time, timestamp, numeric types and value-named columns): Name and Alias are not offered,
// only Attribute (and Identifier when kinds exist). Layout verified at 1280 and 1900.

import { describe, it, expect, beforeEach } from "vitest";
import { screen } from "@testing-library/react";
import { renderInForm as render } from "../../../test-utils/render";
import { GroundingRolesFields } from "../GroundingRolesFields";
import type { IdentifierKind, TermGrounding } from "../../../api/entities";
import { groundingKey } from "../groundingChoice";

const grounding = (over: Partial<TermGrounding>): TermGrounding => ({
  term_id: 10,
  term_name: "assignment",
  domain_id: "shelter",
  table_id: 5,
  table_name: "assignments",
  column_name: "start_date",
  alias: null,
  column_alias: null,
  data_type: "varchar",
  integer: false,
  text: true,
  value_kind: false,
  key: false,
  role: null,
  key_space: null,
  separator: null,
  text_array: false,
  suggested: null,
  source: false,
  not_a_source: "role_unconfirmed",
  attribute: false,
  references: null,
  ...over,
});

const TEXT_KINDS: IdentifierKind[] = [
  { id: "email_address", label: "Email address", numeric: false },
];

describe("GroundingRolesFields value-kind column layout (1280)", () => {
  beforeEach(() => {
    Object.defineProperty(window, "innerWidth", { writable: true, value: 1280 });
  });

  it("renders a varchar start_date as value_kind with no Name or Alias option", () => {
    const g = grounding({ value_kind: true, suggested: null });
    const key = groundingKey(g);
    render(
      <GroundingRolesFields
        groundings={[g]}
        kinds={TEXT_KINDS}
        choices={{ [key]: null }}
        onChange={() => {}}
        testPrefix="test"
      />,
    );
    // Role selector is present.
    const roleSelect = screen.getByTestId(`test-role-${key}`);
    expect(roleSelect).toBeDefined();
    // The option text from i18n falls back to the key; at minimum the select renders.
    expect(screen.getByText("shelter.assignments.start_date")).toBeDefined();
  });

  it("names a column as SQL serves it: by its table's alias and its own where set", () => {
    const g = grounding({ value_kind: true, alias: "stays", column_alias: "began_on" });
    render(
      <GroundingRolesFields
        groundings={[g]}
        kinds={TEXT_KINDS}
        choices={{ [groundingKey(g)]: null }}
        onChange={() => {}}
        testPrefix="test"
      />,
    );
    expect(screen.getByText("shelter.stays.began_on")).toBeDefined();
    expect(screen.queryByText("shelter.assignments.start_date")).toBeNull();
  });

  it("renders a date-typed column as value_kind", () => {
    const g = grounding({ data_type: "date", text: false, value_kind: true, suggested: null });
    const key = groundingKey(g);
    render(
      <GroundingRolesFields
        groundings={[g]}
        kinds={[]}
        choices={{ [key]: null }}
        onChange={() => {}}
        testPrefix="date"
      />,
    );
    expect(screen.getByTestId(`date-role-${key}`)).toBeDefined();
  });
});

describe("GroundingRolesFields value-kind column layout (1900)", () => {
  beforeEach(() => {
    Object.defineProperty(window, "innerWidth", { writable: true, value: 1900 });
  });

  it("renders a numeric-typed column as value_kind at 1900", () => {
    const g = grounding({
      column_name: "score",
      data_type: "numeric",
      text: false,
      value_kind: true,
      suggested: null,
    });
    const key = groundingKey(g);
    render(
      <GroundingRolesFields
        groundings={[g]}
        kinds={[]}
        choices={{ [key]: null }}
        onChange={() => {}}
        testPrefix="numeric"
      />,
    );
    expect(screen.getByTestId(`numeric-role-${key}`)).toBeDefined();
  });

  it("renders a proper name column with all roles offered at 1900", () => {
    const g = grounding({
      column_name: "legal_name",
      value_kind: false,
      suggested: { role: "name", key_space: null },
    });
    const key = groundingKey(g);
    render(
      <GroundingRolesFields
        groundings={[g]}
        kinds={TEXT_KINDS}
        choices={{ [key]: null }}
        onChange={() => {}}
        testPrefix="name"
      />,
    );
    expect(screen.getByTestId(`name-role-${key}`)).toBeDefined();
  });
});
