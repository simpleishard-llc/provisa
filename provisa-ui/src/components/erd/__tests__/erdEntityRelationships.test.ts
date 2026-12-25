// Copyright (c) 2026 Kenneth Stott
// Canary: 1e95c3b7-40da-4f28-9b61-d7a28e5f0c43
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2281: the ERD of one entity, party, with a source table in each of two domains and a stated
// hierarchy, from the relationships as the server lists them: the values table to the hub, each
// source table to the hub and back through its domain's links table, and hub to hub through the
// edges table. No entity table is an orphan, and a pair is one line.

import { describe, expect, it } from "vitest";
import { buildErdElements } from "../erd-model";
import { erdFocusIds } from "../erd-focus";
import { erdGraph } from "../erd-graph";
import type { ListedTable, Relationship } from "../../../types/admin";

const HUB = 1;
const VALUES = 2;
const CRM_LINKS = 3;
const BILLING_LINKS = 4;
const CRM_EDGES = 5;
const CUSTOMERS = 6;
const ACCOUNTS = 7;

const table = (id: number, domainId: string, tableName: string) =>
  ({ id, domainId, tableName, alias: null, columns: [], viewSql: null }) as unknown as ListedTable;

const TABLES = [
  table(HUB, "entities", "party"),
  table(VALUES, "entities", "party__values"),
  table(CRM_LINKS, "crm", "crm_entity_links"),
  table(BILLING_LINKS, "billing", "billing_entity_links"),
  table(CRM_EDGES, "crm", "crm_entity_edges"),
  table(CUSTOMERS, "crm", "customers"),
  table(ACCOUNTS, "billing", "accounts"),
];

const generated = (over: Partial<Record<keyof Relationship, unknown>>) =>
  ({
    targetTableId: HUB,
    sourceColumn: "hub_key",
    targetColumn: "hub_key",
    cardinality: "many-to-one",
    alias: null,
    viaTableId: null,
    viaSourceColumn: null,
    viaTargetColumn: null,
    viaTypeColumn: null,
    viaTypeValue: null,
    withdrawn: false,
    generated: true,
    ...over,
  }) as unknown as Relationship;

const pair = (source: number, name: string, column: string, links: number, back: string) => [
  generated({
    id: `entity:party:${name}`,
    sourceTableId: source,
    sourceColumn: column,
    cypherType: "IS_PARTY",
    viaTableId: links,
    viaSourceColumn: "raw_value",
    viaTargetColumn: "hub_key",
    viaTypeColumn: "source_ref",
    viaTypeValue: `${name}.${column}`,
  }),
  generated({
    id: `entity-source:party:${name}`,
    sourceTableId: HUB,
    targetTableId: source,
    targetColumn: column,
    cardinality: "one-to-many",
    cypherType: back,
    viaTableId: links,
    viaSourceColumn: "hub_key",
    viaTargetColumn: "raw_value",
    viaTypeColumn: "source_ref",
    viaTypeValue: `${name}.${column}`,
  }),
];

const RELATIONSHIPS = [
  generated({
    id: "entity-values:party",
    sourceTableId: VALUES,
    alias: "VALUE_OF",
    cypherType: "VALUE_OF",
  }),
  ...pair(CUSTOMERS, "customers", "name", CRM_LINKS, "HAS_CUSTOMER"),
  ...pair(ACCOUNTS, "accounts", "holder", BILLING_LINKS, "HAS_ACCOUNT"),
  generated({
    id: "entity-edge:CHILD_OF:party:party:crm",
    sourceTableId: HUB,
    cardinality: "one-to-many",
    cypherType: "CHILD_OF",
    viaTableId: CRM_EDGES,
    viaSourceColumn: "from_key",
    viaTargetColumn: "to_key",
    viaTypeColumn: "type",
    viaTypeValue: "CHILD_OF",
  }),
];

const erd = (relationships = RELATIONSHIPS, collapsed: string[] = []) =>
  buildErdElements(TABLES, relationships, [], new Set(collapsed), new Set(), "none");

const lines = (elements: ReturnType<typeof erd>) =>
  elements.edges.map(({ data: e }) => [e.source, e.target, e.label]);

describe("the ERD of an entity over two domains", () => {
  it("leaves no entity table an orphan", () => {
    const elements = erd();
    const joined = new Set(elements.edges.flatMap(({ data: e }) => [e.source, e.target]));
    const orphans = elements.nodes
      .map((n) => n.data)
      .filter((d) => d.type === "table" && !joined.has(d.id));
    expect(orphans).toEqual([]);
  });

  it("joins each source table to the hub through its domain's links table, one line a pair", () => {
    expect(lines(erd())).toEqual([
      ["t:2", "t:1", "VALUE_OF"],
      ["t:6", "t:3", "IS_PARTY N:1"],
      ["t:3", "t:1", "IS_PARTY N:1"],
      ["t:7", "t:4", "IS_PARTY N:1"],
      ["t:4", "t:1", "IS_PARTY N:1"],
      ["t:1", "t:5", "CHILD_OF N:M"],
    ]);
  });

  it("draws the links and edges tables as the junctions they are", () => {
    const spec = erdGraph(erd(), TABLES);
    const junctions = spec.nodes.filter((n) => n.type === "junction").map((n) => n.name);
    expect(junctions).toEqual(["crm_entity_links", "billing_entity_links", "crm_entity_edges"]);
  });

  it("draws one line a pair whichever direction is listed first", () => {
    const listed = lines(erd([...RELATIONSHIPS].reverse()));
    expect(new Set(listed.map((l) => l[2]))).toEqual(
      new Set(["VALUE_OF", "IS_PARTY N:1", "CHILD_OF N:M"]),
    );
    expect(listed).toHaveLength(6);
  });

  it("draws one line a pair to a collapsed domain", () => {
    const listed = lines(erd(RELATIONSHIPS, ["crm"]));
    expect(listed.filter((l) => l.includes("d:crm"))).toEqual([["d:crm", "t:1", "IS_PARTY"]]);
  });

  it("marks the line of the pair when the direction it does not name is the one open", () => {
    const spec = erdGraph(erd(), TABLES);
    const forward = erdFocusIds(spec, [], ["entity:party:customers"]);
    expect(forward).toHaveLength(2);
    expect(erdFocusIds(spec, [], ["entity-source:party:customers"])).toEqual(forward);
  });

  it("draws a lone direction, and two registered ones, each as its own line", () => {
    const back = RELATIONSHIPS.filter((r) => String(r.id) === "entity-source:party:customers");
    expect(lines(erd(back))).toHaveLength(2);
    const registered = RELATIONSHIPS.slice(1, 3).map((r) => ({ ...r, generated: false }));
    expect(lines(erd(registered))).toHaveLength(4);
  });
});
