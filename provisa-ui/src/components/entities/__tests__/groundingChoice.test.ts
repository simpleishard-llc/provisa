// Copyright (c) 2026 SimpleIsHard LLC
// Canary: 7b2e9d41-6a3c-4f18-b5d0-e1c84a2f9d63
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2281 (amended 2026-12-03, ALIASES FROM A COLUMN): an alias choice takes no key space and
// states a separator only for itself; the separator is a literal, sent as typed, and an empty one
// states none. A change of separator is a change of the grounding.

import { describe, it, expect } from "vitest";
import type { TermGrounding } from "../../../api/entities";
import {
  UNDECIDED,
  choiceFor,
  cleanChoice,
  initialChoice,
  kindOf,
  rolesFor,
  sameChoice,
} from "../groundingChoice";

const grounding = (over: Partial<TermGrounding>): TermGrounding => ({
  term_id: 7,
  term_name: "party",
  domain_id: "crm",
  table_id: 1,
  table_name: "companies",
  column_name: "aka",
  data_type: "varchar",
  integer: false,
  value_kind: false,
  key: false,
  role: null,
  key_space: null,
  separator: null,
  text_array: false,
  suggested: { role: "name", key_space: null },
  source: false,
  not_a_source: "role_unconfirmed",
  references: null,
  ...over,
});

describe("groundingChoice for an alias column", () => {
  it("offers a text column the alias role and an integer column none", () => {
    expect(rolesFor(grounding({}), [])).toContain("alias");
    expect(rolesFor(grounding({ data_type: "integer", integer: true }), [])).not.toContain(
      "alias",
    );
  });

  it("starts an alias with no key space and no separator", () => {
    expect(choiceFor(grounding({}), "alias")).toEqual({
      role: "alias",
      key_space: null,
      separator: null,
    });
  });

  it("sends the separator as typed, none for an empty one, and only for an alias", () => {
    expect(cleanChoice({ role: "alias", key_space: "x", separator: " | " })).toEqual({
      role: "alias",
      key_space: null,
      separator: " | ",
    });
    expect(cleanChoice({ role: "alias", key_space: null, separator: "" }).separator).toBeNull();
    expect(cleanChoice({ role: "name", key_space: null, separator: ";" }).separator).toBeNull();
  });

  it("counts a changed separator as a change", () => {
    const held = { role: "alias" as const, key_space: null, separator: ";" };
    expect(sameChoice(held, { ...held })).toBe(true);
    expect(sameChoice(held, { ...held, separator: "," })).toBe(false);
  });
});

describe("groundingChoice for an authoritative key (REQ-2281, amended 2026-12-03)", () => {
  it("offers the authoritative key to a table's key column alone", () => {
    expect(rolesFor(grounding({ data_type: "bigint", integer: true, key: true }), [])).toEqual([
      "key",
    ]);
    expect(rolesFor(grounding({ key: true }), [])).toContain("key");
    expect(rolesFor(grounding({}), [])).not.toContain("key");
    expect(rolesFor(grounding({ data_type: "integer", integer: true }), [])).not.toContain("key");
  });

  it("starts and sends an authoritative key with no key space", () => {
    expect(choiceFor(grounding({ key: true }), "key")).toEqual({
      role: "key",
      key_space: null,
    });
    expect(cleanChoice({ role: "key", key_space: "x" }).key_space).toBeNull();
  });

  it("makes a keyed entity when a choice is an authoritative key, else a resolved one", () => {
    expect(kindOf([{ role: "key", key_space: null }, null])).toBe("keyed");
    expect(kindOf([{ role: "name", key_space: null }, null])).toBe("resolved");
    expect(kindOf([])).toBe("resolved");
  });
});

describe("groundingChoice for a value-kind column (REQ-2281 amended 2026-12-05)", () => {
  const valueKind = (over: Partial<TermGrounding> = {}): TermGrounding =>
    grounding({ value_kind: true, data_type: "date", ...over });

  it("does not offer Name or Alias for a value-kind column", () => {
    expect(rolesFor(valueKind(), [])).not.toContain("name");
    expect(rolesFor(valueKind(), [])).not.toContain("alias");
  });

  it("never offers an attribute: an entity's attributes come from its term (amended 2026-12-07)", () => {
    expect(rolesFor(valueKind(), [])).not.toContain("attribute");
    expect(rolesFor(grounding({ data_type: "integer", integer: true }), [])).not.toContain(
      "attribute",
    );
  });

  it("offers Identifier when the org declares a kind, not when it declares none", () => {
    const numericKind = { id: "zip_code", label: "ZIP code", numeric: false };
    expect(rolesFor(valueKind(), [numericKind])).toContain("identifier");
    expect(rolesFor(valueKind(), [])).not.toContain("identifier");
  });

  it("offers the authoritative key to a value-kind column that is the table key", () => {
    expect(rolesFor(valueKind({ key: true }), [])).toContain("key");
    expect(rolesFor(valueKind(), [])).not.toContain("key");
  });

  it("offers every grounding role for a non-value-kind text column", () => {
    const text = grounding({ value_kind: false, data_type: "varchar" });
    expect(rolesFor(text, [])).toContain("name");
    expect(rolesFor(text, [])).toContain("alias");
    expect(rolesFor(text, [])).not.toContain("attribute");
    expect(rolesFor(text, [])).toContain("identifier");
  });
});

describe("groundingChoice for an undecided column (REQ-2281, amended 2026-12-08)", () => {
  it("starts a column nobody has decided on at undecided, a withdrawn one at Not a source", () => {
    expect(initialChoice(grounding({}), false)).toBe(UNDECIDED);
    expect(initialChoice(grounding({ not_a_source: "withdrawn" }), false)).toBeNull();
    expect(initialChoice(grounding({ suggested: null }), true)).toBe(UNDECIDED);
    expect(initialChoice(grounding({}), true)).toEqual({ role: "name", key_space: null });
  });

  it("starts a withdrawn column at Not a source even when it has a suggested role", () => {
    const withdrawn = grounding({ not_a_source: "withdrawn" });
    expect(withdrawn.suggested).not.toBeNull();
    expect(initialChoice(withdrawn, true)).toBeNull();
  });

  it("tells undecided apart from Not a source", () => {
    expect(sameChoice(UNDECIDED, UNDECIDED)).toBe(true);
    expect(sameChoice(UNDECIDED, null)).toBe(false);
    expect(sameChoice(null, UNDECIDED)).toBe(false);
  });
});
