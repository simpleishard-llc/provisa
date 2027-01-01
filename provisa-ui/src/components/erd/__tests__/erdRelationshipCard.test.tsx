// Copyright (c) 2026 Kenneth Stott
// Canary: 57c1e8a3-0f6d-4b29-9a7e-e4d20b83f61c
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2187: a line hovered in the ERD shows its relationship's card, and one clicked opens the same
// relationship: through a junction by either leg, merged with its reverse, or to a collapsed
// domain. ErdPanel is real; the graph it hands its spec to is a stand-in that draws each line as a
// button and shows the card the panel gives for what is hovered.

import { useState, type ReactNode } from "react";
import { fireEvent, screen, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { render } from "../../../test-utils/render";
import type { GraphSpec } from "../../provisa-graph/model";
import type { ListedTable, Relationship } from "../../../types/admin";
import type { ErdOpens } from "../useErdOpens";

type Hover = { kind: "node" | "edge"; id: string };
function StubGraph({
  graph,
  onNodeClick,
  onEdgeClick,
  hoverCard,
  onCollapsedChange,
}: {
  graph: GraphSpec;
  onNodeClick: (id: string, data: (k: string) => unknown) => void;
  onEdgeClick?: (id: string, data: (k: string) => unknown) => void;
  hoverCard: (h: Hover) => ReactNode;
  onCollapsedChange: (next: Set<string>) => void;
}) {
  const [hover, setHover] = useState<Hover | null>(null);
  const card = hover ? hoverCard(hover) : null;
  return (
    <div>
      {graph.edges.map((e) => (
        <button
          key={e.id}
          data-testid="line"
          data-ends={`${e.source}>${e.target}`}
          onClick={() => onEdgeClick?.(e.id, (k) => (e.data as Record<string, unknown>)[k])}
          onMouseEnter={() => setHover({ kind: "edge", id: e.id })}
        />
      ))}
      {graph.nodes.map((n) => (
        <button
          key={n.id}
          data-testid={`box-${n.id}`}
          onClick={() => onNodeClick(n.id, (k) => (n.data as Record<string, unknown>)[k])}
        />
      ))}
      <button data-testid="node" onMouseEnter={() => setHover({ kind: "node", id: "t:1" })} />
      <button data-testid="collapse" onClick={() => onCollapsedChange(new Set(["d:hr"]))} />
      <div data-testid="card">{card === undefined ? "the graph's own" : card}</div>
    </div>
  );
}
vi.mock("../../provisa-graph/ProvisaGraph", () => ({
  ProvisaGraph: (props: Parameters<typeof StubGraph>[0]) => <StubGraph {...props} />,
}));

import { ErdPanelAt } from "../../../test-utils/ErdPanelAt";

const table = (id: number, domainId: string, name: string, columns: [string, string][]) =>
  ({
    id,
    tableName: `raw_${name}`,
    sqlName: name,
    sqlSchema: domainId,
    domainId,
    sourceId: "src",
    columns: columns.map(([columnName, computedSqlAlias]) => ({ columnName, computedSqlAlias })),
    withdrawn: false,
    sourceWithdrawn: false,
  }) as unknown as ListedTable;
const TABLES = [
  table(1, "sales", "orders", [
    ["CustId", "cust_id"],
    ["Region", "region"],
  ]),
  table(2, "hr", "customers", [
    ["Id", "id"],
    ["Region", "region"],
  ]),
  table(3, "sales", "order_customers", [["Id", "id"]]),
];
const rel = (over: Partial<Relationship>) =>
  ({
    id: "orders-to-customers",
    sourceTableId: 1,
    targetTableId: 2,
    sourceTableName: "raw_orders",
    targetTableName: "raw_customers",
    sourceColumn: "CustId",
    targetColumn: "Id",
    cardinality: "many-to-one",
    alias: null,
    computedCypherAlias: "PLACED_BY",
    cypherType: "PLACED_BY",
    graphqlAlias: "placedBy",
    physicalName: "placed_by",
    disableCypher: false,
    relationKind: "lookup",
    relationKindConfirmed: false,
    needsReview: false,
    viaTableId: null,
    viaTableName: null,
    withdrawn: false,
    ...over,
  }) as unknown as Relationship;

const opened = vi.fn();
const tableOpened = vi.fn();
const EVERY = { table: () => true, relationships: true, entities: true };
let opens: ErdOpens = EVERY;
const open = (...relationships: Relationship[]) =>
  render(
    <ErdPanelAt
      tables={TABLES}
      relationships={relationships}
      domains={[]}
      checkedDomains={null}
      opens={opens}
      onTableClick={tableOpened}
      onRelationshipClick={opened}
    />,
  );
const card = () => screen.getByTestId("card");
const facts = () =>
  Object.fromEntries(
    [...card().querySelectorAll("dl > div")].map((d) => [
      d.querySelector("dt")!.textContent,
      d.querySelector("dd")!.textContent,
    ]),
  );

beforeEach(() => {
  opened.mockClear();
  tableOpened.mockClear();
  opens = EVERY;
});

describe("the ERD's card for a relationship", () => {
  it("says its name, join, cardinality, kind and the names it is queried by", () => {
    open(rel({}));
    fireEvent.mouseEnter(screen.getByTestId("line"));
    expect(within(card()).getByText("PLACED_BY", { selector: "b" })).toBeInTheDocument();
    expect(facts()).toEqual({
      Join: "orders.cust_id → customers.id",
      Cardinality: "many-to-one",
      Kind: "Suggested: Lookup",
      GraphQL: "placedBy",
      SQL: "placed_by",
      Cypher: "PLACED_BY",
    });
  });

  it("says a confirmed kind plainly, and names a composite key's columns in order", () => {
    open(
      rel({
        relationKindConfirmed: true,
        sourceColumn: "CustId,Region",
        targetColumn: "Id,Region",
      }),
    );
    fireEvent.mouseEnter(screen.getByTestId("line"));
    expect(facts().Kind).toBe("Lookup");
    expect(facts().Join).toBe("orders.cust_id, orders.region → customers.id, customers.region");
  });

  it("leaves out what the relationship has no value for", () => {
    open(rel({ graphqlAlias: null, physicalName: null, disableCypher: true, targetColumn: null }));
    fireEvent.mouseEnter(screen.getByTestId("line"));
    expect(Object.keys(facts())).toEqual(["Cardinality", "Kind"]);
  });

  it("says that it waits for a review, and that it is withdrawn", () => {
    open(rel({ needsReview: true, withdrawn: true }));
    fireEvent.mouseEnter(screen.getByTestId("line"));
    expect(facts().State).toBe("Needs review, Withdrawn");
  });

  it("is the graph's own for a table", () => {
    open(rel({}));
    fireEvent.mouseEnter(screen.getByTestId("node"));
    expect(card()).toHaveTextContent("the graph's own");
  });
});

describe("a reader who may not open an item", () => {
  it("is offered no click on it, and still reads the relationship's card", () => {
    opens = { table: (tb) => tb.domainId === "hr", relationships: false, entities: false };
    open(rel({}));
    fireEvent.click(screen.getByTestId("box-t:1"));
    fireEvent.click(screen.getByTestId("line"));
    expect(tableOpened).not.toHaveBeenCalled();
    expect(opened).not.toHaveBeenCalled();
    fireEvent.click(screen.getByTestId("box-t:2"));
    expect(tableOpened).toHaveBeenCalledExactlyOnceWith(2, "raw_customers");
    fireEvent.mouseEnter(screen.getByTestId("line"));
    expect(facts().Kind).toBe("Suggested: Lookup");
  });
});

describe("the relationship a line opens is the one its card describes", () => {
  it("through a junction, by either leg", () => {
    open(rel({ id: "via" as never, viaTableId: 3, viaTableName: "order_customers" }));
    const legs = screen.getAllByTestId("line");
    expect(legs.map((l) => l.dataset.ends)).toEqual(["t:1>t:3", "t:3>t:2"]);
    for (const leg of legs) {
      fireEvent.mouseEnter(leg);
      expect(facts()["Junction table"]).toBe("order_customers");
      expect(facts().Join).toBe("orders.cust_id → customers.id");
      fireEvent.click(leg);
    }
    expect(opened.mock.calls).toEqual([["via"], ["via"]]);
  });

  it("merged with its reverse, the one drawn", () => {
    const reverse = {
      id: "reverse" as never,
      sourceTableId: 2,
      targetTableId: 1,
      sourceColumn: "Id",
      targetColumn: "CustId",
    };
    open(rel({ id: "forward" as never }), rel(reverse));
    const line = screen.getByTestId("line");
    expect(line.dataset.ends).toBe("t:1>t:2");
    fireEvent.mouseEnter(line);
    // The relationship's own cardinality, not the N:M the merged line is labelled.
    expect(facts().Cardinality).toBe("many-to-one");
    expect(facts().Join).toBe("orders.cust_id → customers.id");
    fireEvent.click(line);
    expect(opened).toHaveBeenCalledWith("forward");
  });

  it("to a collapsed domain", () => {
    open(rel({}));
    fireEvent.click(screen.getByTestId("collapse"));
    const line = screen.getByTestId("line");
    expect(line.dataset.ends).toBe("t:1>d:hr");
    fireEvent.mouseEnter(line);
    expect(facts().Join).toBe("orders.cust_id → customers.id");
    fireEvent.click(line);
    expect(opened).toHaveBeenCalledWith("orders-to-customers");
  });
});
