// Copyright (c) 2026 Kenneth Stott
// Canary: 2d08ff4b-5570-46db-bf91-7be15acaf637
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2366 (amended 2026-12-28): each tab of a relationship's edit form holds the fields its read
// view shows there. What a junction's relationship is named from is on Names, not on Join.

import { describe, expect, it, vi } from "vitest";
import { render, screen } from "../../../test-utils/render";
import type { Relationship } from "../../../types/admin";
import type { RelationshipSection } from "../relationshipSections";
import { EMPTY_FORM, type RelForm } from "../relationship-types";
import { RelationshipEdit } from "../RelationshipEdit";

const rel: Relationship = {
  id: 3,
  sourceTableId: 1,
  targetTableId: 2,
  sourceTableName: "billing",
  sourceDomainId: "sales",
  targetTableName: "customers",
  sourceColumn: "customer_id",
  targetColumn: "id",
  cardinality: "many-to-one",
  materialize: false,
  refreshInterval: 300,
  targetFunctionName: null,
  functionArg: null,
  alias: null,
  graphqlAlias: "customer",
  physicalName: "billing_customer",
  computedCypherAlias: "HAS_CUSTOMER",
  autoSuggested: false,
  disableCypher: false,
  sameEntity: false,
  relationKind: "identity",
  relationKindConfirmed: false,
  needsReview: false,
  withdrawn: false,
  parameters: [],
  viaTableId: null,
  viaTableName: null,
  viaSourceColumn: null,
  viaTargetColumn: null,
  viaTypeColumn: null,
  viaTypeValue: null,
  viaLabelSource: null,
  shape: "direct",
  properties: [],
  cypherType: "HAS_CUSTOMER",
};

const form: RelForm = {
  ...EMPTY_FORM,
  id: "billing-customer",
  originalId: "billing-customer",
  sourceTableId: "billing",
  sourceColumn: "customer_id",
  targetTableId: "customers",
  targetColumn: "id",
};
const through: RelForm = {
  ...form,
  junctionDeclared: true,
  viaTable: "billing_links",
  viaSourceColumn: "billing_id",
  viaTargetColumn: "customer_id",
  viaLabelSource: "table",
};
const show = (section: RelationshipSection, shown: RelForm) =>
  render(
    <RelationshipEdit
      rel={rel}
      section={section}
      form={shown}
      setForm={vi.fn()}
      tables={[]}
      functions={[]}
      domainsEnabled={false}
    />,
  );
const label = () => screen.queryByTestId("rel-edit-via-label-source");

describe("a relationship's edit form, tab by tab", () => {
  it("sets what a junction's relationship is named from on Names, and only there", () => {
    const names = show("names", through);
    expect(label()).toHaveValue("Table name");
    names.unmount();
    const join = show("join", through);
    expect(screen.getByTestId("rel-edit-via-table")).toBeInTheDocument();
    expect(label()).toBeNull();
    join.unmount();
    show("names", form);
    expect(label()).toBeNull();
  });

  it("writes the join in one line on Overview as the form has it", () => {
    const direct = show("overview", form);
    expect(screen.getByText("billing.customer_id → customers.id")).toBeInTheDocument();
    direct.unmount();
    const junction = show("overview", through);
    expect(
      screen.getByText("billing.customer_id → billing_links → customers.id"),
    ).toBeInTheDocument();
    junction.unmount();
    show("overview", {
      ...form,
      targetType: "function",
      targetFunctionName: "credit",
      functionArg: "customer",
    });
    expect(screen.getByText("billing.customer_id → credit(customer)")).toBeInTheDocument();
  });
});
