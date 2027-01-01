// Copyright (c) 2026 Kenneth Stott
// Canary: 386193fa-9d58-4f72-8d48-8c910fe959fc
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1652 (amended 2026-11-06): a relationship whose declared one side holds values more than once
// says so on itself: the column, how many values and what to do, never a value; on every tab and
// while it is edited, read again once it is corrected.

import { beforeEach, describe, it, expect, vi } from "vitest";
import { render, screen, waitFor } from "../../../test-utils/render";
import type { Relationship } from "../../../types/admin";
import type { RelationshipRepeats as Read } from "../../../api/contextViews";
import { RELATIONSHIP_SECTIONS, type RelationshipSection } from "../relationshipSections";
import { EMPTY_FORM, type RelForm } from "../relationship-types";

const auth = vi.hoisted(() => ({ capabilities: ["create_relationship"] as string[] }));
vi.mock("../../../context/AuthContext", () => ({ useAuth: () => auth }));
const read = vi.hoisted(() => vi.fn());
vi.mock("../../../api/contextViews", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../api/contextViews")>()),
  fetchRelationshipRepeats: read,
}));

import { RelationshipDetail } from "../RelationshipDetail";

const rel: Relationship = {
  id: 3,
  sourceTableId: 1,
  targetTableId: 2,
  sourceTableName: "orders",
  sourceDomainId: "sales",
  targetTableName: "customers",
  sourceColumn: "customer_code",
  targetColumn: "code",
  cardinality: "many-to-one",
  materialize: false,
  refreshInterval: 300,
  targetFunctionName: null,
  functionArg: null,
  alias: null,
  graphqlAlias: "customer",
  physicalName: "order_customer",
  computedCypherAlias: "HAS_CUSTOMER",
  autoSuggested: false,
  disableCypher: false,
  sameEntity: false,
  relationKind: "related",
  relationKindConfirmed: true,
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

const detail = (
  shown: Relationship,
  {
    section = "overview",
    canManage = true,
    editing = null,
  }: { section?: RelationshipSection; canManage?: boolean; editing?: RelForm | null } = {},
) => (
  <RelationshipDetail
    rel={shown}
    section={section}
    onSection={vi.fn()}
    editingRel={editing}
    setEditingRel={vi.fn()}
    canManage={canManage}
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

const answer = (repeats: Read["repeats"], unread = 0) =>
  read.mockResolvedValue({ repeats, unread });

beforeEach(() => {
  read.mockReset();
});

describe("a relationship whose one side repeats values", () => {
  it.each(RELATIONSHIP_SECTIONS)("says so on its %s tab, with what to do", async (section) => {
    answer([{ end: "target", count: 3 }]);
    render(detail(rel, { section }));
    const said = await screen.findByTestId("relationship-repeats");
    expect(said).toHaveTextContent(
      'customers.code is the "one" side of this relationship, but 3 of its values appear on more than one row.',
    );
    expect(said).toHaveTextContent(
      "Correct the cardinality, or make the relationship many-to-many through a junction table.",
    );
    expect(read).toHaveBeenCalledWith("3");
  });

  it("names the source where that is the one side, and each side of a one-to-one", async () => {
    answer([
      { end: "source", count: 1 },
      { end: "target", count: 2 },
    ]);
    render(detail({ ...rel, cardinality: "one-to-one" }));
    expect(await screen.findByTestId("relationship-repeats-source")).toHaveTextContent(
      'orders.customer_code is the "one" side of this relationship, but 1 of its values appears on more than one row.',
    );
    expect(screen.getByTestId("relationship-repeats-target")).toHaveTextContent("customers.code");
  });

  it("still says so while the form that corrects it is open", async () => {
    answer([{ end: "target", count: 3 }]);
    render(
      detail(rel, {
        section: "join",
        editing: { ...EMPTY_FORM, id: "3", originalId: "3", sourceTableId: "orders" },
      }),
    );
    expect(await screen.findByTestId("relationship-repeats")).toBeInTheDocument();
  });

  it("reads again once its cardinality is corrected, and shows nothing of the old answer", async () => {
    answer([{ end: "target", count: 3 }]);
    const view = render(detail(rel));
    await screen.findByTestId("relationship-repeats");
    answer([]);
    view.rerender(detail({ ...rel, cardinality: "one-to-many" }));
    expect(screen.queryByTestId("relationship-repeats")).toBeNull();
    await waitFor(() => expect(read).toHaveBeenCalledTimes(2));
    expect(screen.queryByTestId("relationship-repeats")).toBeNull();
  });
});

describe("a relationship with nothing repeated to say", () => {
  it("shows nothing where its one side repeats nothing", async () => {
    answer([]);
    render(detail(rel));
    await waitFor(() => expect(read).toHaveBeenCalled());
    expect(screen.queryByTestId("relationship-repeats")).toBeNull();
    expect(screen.queryByTestId("relationship-repeats-unread")).toBeNull();
  });

  it("says a side its reader cannot read was not checked", async () => {
    answer([], 1);
    render(detail(rel));
    expect(await screen.findByTestId("relationship-repeats-unread")).toHaveTextContent(
      "Not checked for repeated values",
    );
  });

  it("says a check that failed did", async () => {
    read.mockRejectedValue(new Error("the source did not answer"));
    render(detail(rel));
    expect(await screen.findByTestId("relationship-repeats-problem")).toHaveTextContent(
      "the source did not answer",
    );
  });

  it("asks nothing for a withdrawn one, one onto a function, or a reader who cannot change it", () => {
    const view = render(detail({ ...rel, withdrawn: true }));
    view.rerender(detail({ ...rel, targetFunctionName: "score" }));
    view.rerender(detail(rel, { canManage: false }));
    expect(read).not.toHaveBeenCalled();
  });
});
