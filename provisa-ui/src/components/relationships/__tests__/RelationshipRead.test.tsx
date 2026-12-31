// Copyright (c) 2026 Kenneth Stott
// Canary: 4b1c33df-756a-4e92-a49d-126eb7fd091a
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// A relationship's panel shows every value of the relationship, under its edit form's labels, an
// empty one as "—". A junction-backed edge shows the Cypher type a pattern matches, as its list
// row does, not the alias the server would derive for a plain edge.

import { describe, it, expect, vi } from "vitest";
import { render, screen, within } from "../../../test-utils/render";
import type { ListedTable, Relationship } from "../../../types/admin";

const auth = vi.hoisted(() => ({ capabilities: ["table_registration"] as string[] }));
vi.mock("../../../context/AuthContext", () => ({ useAuth: () => auth }));

import { RelationshipDetail } from "../RelationshipDetail";
import { PanelExpandedContext } from "../../list/panelActions";
import type { RelationshipSection } from "../relationshipSections";

const base: Relationship = {
  id: 7,
  sourceTableId: 1,
  targetTableId: 2,
  sourceTableName: "pets",
  sourceDomainId: "zoo",
  targetTableName: "pets",
  sourceColumn: "id",
  targetColumn: "id",
  cardinality: "one-to-many",
  materialize: true,
  refreshInterval: 600,
  targetFunctionName: null,
  functionArg: null,
  alias: null,
  graphqlAlias: "bondedPairs",
  physicalName: "bonded_pairs",
  computedCypherAlias: "HAS_BONDED_PAIRS",
  autoSuggested: false,
  disableCypher: false,
  sameEntity: false,
  relationKind: "identity",
  relationKindConfirmed: false,
  needsReview: false,
  withdrawn: false,
  parameters: [],
  viaTableId: 9,
  viaTableName: "pet_relations",
  viaSourceColumn: "pet_id",
  viaTargetColumn: "other_pet_id",
  viaTypeColumn: "relation_type",
  viaTypeValue: "bonded pair",
  viaLabelSource: "column",
  shape: "junction",
  properties: [],
  // The type the server serves the junction edge as (its nomination, upper-snaked).
  cypherType: "BONDED_PAIR",
};

/** The detail on one of its tabs; on none, all of its sections together, as expanded. */
function show(
  rel: Relationship,
  domainsEnabled = true,
  tables: ListedTable[] = [],
  section: RelationshipSection | null = null,
) {
  const detail = (
    <RelationshipDetail
      rel={rel}
      section={section ?? "overview"}
      onSection={vi.fn()}
      editingRel={null}
      setEditingRel={vi.fn()}
      canManage={false}
      onStartEdit={vi.fn()}
      onDuplicate={vi.fn()}
      onReverse={vi.fn()}
      onDelete={vi.fn()}
      onEditSave={vi.fn()}
      saving={null}
      problem=""
      tables={tables}
      refetchTables={() => Promise.resolve()}
      functions={[]}
      tableDomainById={{ "2": "zoo" }}
      domainsEnabled={domainsEnabled}
      actingRole={null}
    />
  );
  render(
    <PanelExpandedContext.Provider value={section === null}>
      {detail}
    </PanelExpandedContext.Provider>,
  );
}

/** A group's fields, label to value, in the order shown. */
function fields(testId: string): [string, string][] {
  const list = screen.getByTestId(testId);
  const labels = within(list).queryAllByRole("term");
  return labels.map((dt) => [dt.textContent ?? "", dt.nextElementSibling?.textContent ?? ""]);
}

describe("a relationship's read view", () => {
  it("shows every value of a junction-backed edge, under the edit form's labels", () => {
    show(base);
    expect(fields("relationship-read-names")).toEqual([
      // The type a Cypher pattern matches: the discriminator value it is nominated by.
      ["CQL Alias (UPPER_SNAKE)", "BONDED_PAIR"],
      ["GQL Alias (camelCase)", "bondedPairs"],
      ["API name", "bonded_pairs"],
      ["Name the relationship from", "Relationship type value"],
      ["Exclude from Cypher", "No"],
    ]);
    expect(fields("relationship-read-source")).toEqual([
      ["Domain", "zoo"],
      ["Table", "pets"],
      ["Column", "id"],
    ]);
    expect(fields("relationship-read-target")).toEqual([
      ["Type", "Table"],
      ["Domain", "zoo"],
      ["Table", "pets"],
      ["Column", "id"],
    ]);
    // REQ-2366: what holds for the whole relationship is not listed under Target.
    expect(fields("relationship-read-refresh")).toEqual([
      ["Materialize", "Yes"],
      ["Refresh Interval (s)", "600"],
    ]);
    expect(fields("relationship-read-meaning")).toEqual([
      // REQ-2371: the kind, read as suggested until a steward confirms it.
      ["Kind", "Suggested: Identity"],
      ["Same entity", "No"],
    ]);
    expect(fields("relationship-read-overview")).toEqual([
      ["Join", "pets.id → pet_relations → pets.id"],
      ["CQL Alias (UPPER_SNAKE)", "BONDED_PAIR"],
      ["Cardinality", "one-to-many"],
      ["Kind", "Suggested: Identity"],
    ]);
    expect(fields("relationship-read-junction")).toEqual([
      ["Junction table", "pet_relations"],
      ["Column linking to the source", "pet_id"],
      ["Column linking to the target", "other_pet_id"],
      ["Relationship type column", "relation_type"],
      ["Relationship type value", "bonded pair"],
    ]);
    expect(screen.queryByText("HAS_BONDED_PAIRS")).toBeNull();
  });

  // REQ-2459: the ERD draws a junction as its relationship's line, and choosing the line shows it.
  it("lists the junction's columns, where the reader has the junction", () => {
    const column = (columnName: string, alias: string | null, dataType: string) => ({
      columnName,
      alias,
      dataType,
    });
    const junction = {
      id: 9,
      tableName: "pet_relations",
      columns: [column("pet_id", null, "integer"), column("rel_type", "relation", "varchar")],
    } as unknown as ListedTable;
    show(base, true, [junction]);
    expect(fields("relationship-read-junction-columns")).toEqual([
      ["pet_id", "integer"],
      ["relation", "varchar"],
    ]);
  });

  it("says nothing of the columns of a junction the reader does not have", () => {
    show(base);
    expect(screen.queryByTestId("relationship-read-junction-columns")).toBeNull();
  });

  it("shows an empty value as a dash, and a direct join as one, not field by field", () => {
    show({
      ...base,
      graphqlAlias: null,
      physicalName: null,
      materialize: false,
      viaTableId: null,
      viaTableName: null,
      viaSourceColumn: null,
      viaTargetColumn: null,
      viaTypeColumn: null,
      viaTypeValue: null,
      viaLabelSource: null,
      shape: "direct",
      properties: [],
    });
    const names = Object.fromEntries(fields("relationship-read-names"));
    // A plain edge: no alias of its own, so the one the server derives, marked as derived.
    expect(names["CQL Alias (UPPER_SNAKE)"]).toBe("HAS_BONDED_PAIRS");
    // On Overview and on Names.
    expect(screen.getAllByText("HAS_BONDED_PAIRS")).toHaveLength(2);
    for (const name of screen.getAllByText("HAS_BONDED_PAIRS"))
      expect(name).toHaveStyle({ fontStyle: "italic" });
    expect(names["GQL Alias (camelCase)"]).toBe("—");
    expect(names["API name"]).toBe("—");
    expect(Object.fromEntries(fields("relationship-read-refresh"))["Refresh Interval (s)"]).toBe(
      "—",
    );
    expect(names).not.toHaveProperty("Name the relationship from");
    expect(screen.getByTestId("relationship-read-direct")).toHaveTextContent(
      "Direct join, no junction",
    );
    expect(screen.queryByTestId("relationship-read-junction")).toBeNull();
    expect(fields("relationship-read-overview")[0]).toEqual(["Join", "pets.id → pets.id"]);
  });

  it("lists the parameters the edge feeds, each with its source column (REQ-2099)", () => {
    show({
      ...base,
      parameters: [
        { parameter: "customer_id", sourceColumn: "id" },
        { parameter: "plan", sourceColumn: "plan" },
      ],
    });
    expect(fields("relationship-read-parameters")).toEqual([
      ["customer_id", "id"],
      ["plan", "plan"],
    ]);
  });

  it("shows no parameters section for an edge that feeds none", () => {
    show(base);
    expect(screen.queryByTestId("relationship-read-parameters")).toBeNull();
  });

  it("shows a computed edge's function and argument as its target", () => {
    show({
      ...base,
      targetTableId: null,
      targetTableName: "",
      targetColumn: null,
      targetFunctionName: "pet_age",
      functionArg: "pet_id",
      viaTableName: null,
      shape: "direct",
    });
    expect(fields("relationship-read-overview")[0]).toEqual(["Join", "pets.id → pet_age(pet_id)"]);
    expect(fields("relationship-read-target").slice(0, 3)).toEqual([
      ["Type", "Function (computed)"],
      ["Function", "pet_age"],
      ["Function Arg (receives source column)", "pet_id"],
    ]);
    // A computed edge has no junction in its form, nor in its read view.
    expect(screen.queryByTestId("relationship-read-junction")).toBeNull();
    expect(screen.queryByTestId("relationship-read-direct")).toBeNull();
  });

  it("leaves out the domain fields where domains are off, as the form does", () => {
    show(base, false);
    expect(fields("relationship-read-source").map(([label]) => label)).toEqual(["Table", "Column"]);
  });

  it("links the source, target and junction tables to their table's detail", () => {
    auth.capabilities = ["table_registration"];
    show(base);
    const links: [string, string, string][] = [
      ["relationship-read-source-table", "pets", "/tables?table=1"],
      ["relationship-read-target-table", "pets", "/tables?table=2"],
      ["relationship-read-junction-table", "pet_relations", "/tables?table=9"],
    ];
    for (const [testId, name, href] of links) {
      const link = screen.getByTestId(testId);
      expect(link.tagName).toBe("A");
      expect(link).toHaveTextContent(name);
      expect(link).toHaveAttribute("href", href);
    }
  });

  it("shows the table names as plain text to a viewer who cannot open the Tables page", () => {
    auth.capabilities = ["query_development"];
    show(base);
    for (const testId of [
      "relationship-read-source-table",
      "relationship-read-target-table",
      "relationship-read-junction-table",
    ])
      expect(screen.getByTestId(testId)).not.toHaveAttribute("href");
    expect(fields("relationship-read-junction")[0]).toEqual(["Junction table", "pet_relations"]);
  });
});
