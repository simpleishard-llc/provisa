// Copyright (c) 2026 Kenneth Stott
// Canary: 5a9e3c71-2d84-4f6b-9b10-c8e47d2a6f35
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2371: a relationship's edit form sets its kind, identity, lookup, hierarchical or related
// (amended 2026-12-03), in a standard Select. Until a steward picks one the Select shows the
// suggested kind and holds no value, so a save states none; a pick confirms it. A one-to-one
// cannot be hierarchical, so that option is disabled for it.

import { useState } from "react";
import { describe, it, expect, vi } from "vitest";
import userEvent from "@testing-library/user-event";
import { render, screen, within } from "../../../test-utils/render";
import type { Relationship } from "../../../types/admin";
import { EMPTY_FORM, type RelForm } from "../relationship-types";

const auth = vi.hoisted(() => ({ capabilities: ["table_registration"] as string[] }));
vi.mock("../../../context/AuthContext", () => ({ useAuth: () => auth }));

import { RelationshipDetail } from "../RelationshipDetail";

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

/** The edit form over ``shown``, holding its own state; ``seen`` gets every form it is set to. */
function Editing({
  shown,
  start,
  seen,
}: {
  shown: Relationship;
  start: RelForm;
  seen: (f: RelForm | null) => void;
}) {
  const [editing, setEditing] = useState<RelForm | null>(start);
  return (
    <RelationshipDetail
      rel={shown}
      section="meaning"
      onSection={vi.fn()}
      editingRel={editing}
      setEditingRel={(f) => {
        seen(f);
        setEditing(f);
      }}
      canManage
      onStartEdit={vi.fn()}
      onDuplicate={vi.fn()}
      onDelete={vi.fn()}
      onEditSave={vi.fn()}
      saving={null}
      problem=""
      tables={[]}
      refetchTables={() => Promise.resolve()}
      functions={[]}
      tableDomainById={{}}
      domainsEnabled={false}
      actingRole={null}
    />
  );
}

function kindField(): HTMLElement {
  return screen.getByRole("textbox", { name: "Kind" });
}

/** Open the kind's list and return it. */
async function openKinds(): Promise<HTMLElement> {
  const field = kindField();
  await userEvent.click(field);
  return vi.waitFor(() => {
    const id = field.getAttribute("aria-controls");
    const open = id === null ? null : document.getElementById(id);
    if (open === null) throw new Error("the kind's list is not open");
    return open;
  });
}

describe("a relationship's kind (REQ-2371)", () => {
  it("shows the suggested kind until a steward picks one, and a pick confirms it", async () => {
    const seen = vi.fn();
    render(<Editing shown={rel} start={form} seen={seen} />);
    const field = kindField();
    expect(field).toHaveValue("");
    expect(field).toHaveAttribute("placeholder", "Suggested: Identity");
    const list = await openKinds();
    await userEvent.click(within(list).getByRole("option", { name: "Related", hidden: true }));
    expect(seen).toHaveBeenLastCalledWith(expect.objectContaining({ relationKind: "related" }));
    expect(kindField()).toHaveValue("Related");
  });

  it("lists the four kinds", async () => {
    render(<Editing shown={rel} start={form} seen={vi.fn()} />);
    const list = await openKinds();
    expect(
      within(list)
        .getAllByRole("option", { hidden: true })
        .map((o) => o.textContent),
    ).toEqual(["Identity", "Lookup", "Hierarchical", "Related"]);
  });

  it("shows a suggested lookup and lets a steward pick hierarchical", async () => {
    const seen = vi.fn();
    render(<Editing shown={{ ...rel, relationKind: "lookup" }} start={form} seen={seen} />);
    expect(kindField()).toHaveAttribute("placeholder", "Suggested: Lookup");
    const list = await openKinds();
    await userEvent.click(within(list).getByRole("option", { name: "Hierarchical", hidden: true }));
    expect(seen).toHaveBeenLastCalledWith(
      expect.objectContaining({ relationKind: "hierarchical" }),
    );
  });

  it("disables hierarchical for a one-to-one, which has no one side to be the parent", async () => {
    render(
      <Editing
        shown={{ ...rel, cardinality: "one-to-one" }}
        start={{ ...form, cardinality: "one-to-one" }}
        seen={vi.fn()}
      />,
    );
    const list = await openKinds();
    expect(
      within(list).getByRole("option", { name: "Hierarchical", hidden: true }),
    ).toHaveAttribute("data-combobox-disabled");
    expect(within(list).getByRole("option", { name: "Related", hidden: true })).not.toHaveAttribute(
      "data-combobox-disabled",
    );
  });

  it("shows a confirmed kind as its value, with no suggestion", () => {
    render(
      <Editing
        shown={{ ...rel, relationKind: "related", relationKindConfirmed: true }}
        start={{ ...form, relationKind: "related" }}
        seen={vi.fn()}
      />,
    );
    expect(kindField()).toHaveValue("Related");
    expect(kindField()).not.toHaveAttribute("placeholder");
  });
});
