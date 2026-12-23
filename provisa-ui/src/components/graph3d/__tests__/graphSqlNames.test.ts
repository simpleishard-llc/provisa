// Copyright (c) 2026 SimpleIsHard LLC
// Canary: b7c09b18-da59-455a-9902-036bc6278904
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2174: a graph names a table and a column by the name SQL serves each by: its alias where one
// is set, else its registered name. The ids, and the registered name Open in ERD finds a table by,
// are unchanged.

import { describe, expect, it } from "vitest";
import type { GraphData } from "../graphModel";
import { erdHref, nodeHref } from "../nodeHref";
import { inputLabel } from "../nodeNames";
import {
  glossaryGraph,
  ontologyQuery,
  productMapGraph,
  type ProductRow,
  type TermRow,
} from "../ontologyData";
import { tableColumnsQuery, withTableColumns } from "../tableColumns";
import { reader } from "./termServer";

const ALIASED = {
  columnKey: "7:qty",
  columnName: "qty",
  columnAlias: "quantity",
  tableId: 7,
  tableName: "get_inventory",
  tableAlias: "inventory",
  domainId: "pet-store",
};
const PLAIN = {
  columnKey: "8:status",
  columnName: "status",
  columnAlias: null,
  tableId: 8,
  tableName: "orders",
  tableAlias: null,
  domainId: "pet-store",
};
const TABLES = [
  { id: 7, domainId: "pet-store", tableName: "get_inventory", alias: "inventory" },
  { id: 8, domainId: "pet-store", tableName: "orders", alias: null },
];

const term = (over: Partial<TermRow>): TermRow => ({
  id: 1,
  name: "Stock",
  definition: null,
  refCount: 2,
  deprecated: false,
  retired: false,
  status: "approved",
  grounding: "grounded",
  domains: [{ domainId: "pet-store" }],
  ...over,
});

const label = (g: GraphData, id: string) => g.nodes.find((n) => n.id === id)?.label;

const GRAPHS: [string, (terms: TermRow[]) => GraphData][] = [
  ["the Ontology graph", (terms) => glossaryGraph(terms, [])],
  ["the Product map", (terms) => productMapGraph(terms, [])],
];

describe.each(GRAPHS)("%s names by SQL's names", (_name, graph) => {
  it("a grounded column and its table, whose own rows the role cannot read", () => {
    const g = graph([
      term({
        refs: [ALIASED, PLAIN].map((r) => ({ ...r, registeredTable: null, column: null })),
      }),
    ]);
    expect(label(g, "t:7")).toBe("pet-store.inventory");
    expect(label(g, "c:7:qty")).toBe("inventory.quantity");
    expect(label(g, "t:8")).toBe("pet-store.orders");
    expect(label(g, "c:8:status")).toBe("orders.status");
  });

  it("a class term's tables, and those it says are not declared one entity", () => {
    const g = graph([term({ tables: TABLES, identityGap: true })]);
    expect(label(g, "t:7")).toBe("pet-store.inventory");
    expect(label(g, "t:8")).toBe("pet-store.orders");
    expect(g.nodes.find((n) => n.id === "term:1")?.unlinkedTables).toEqual([
      "pet-store.inventory",
      "pet-store.orders",
    ]);
  });

  it("a view, the statement its Lineage action reads it by", () => {
    const g = graph([term({ tables: [{ ...TABLES[0], sourceId: "__derived__" }] })]);
    expect(g.nodes.find((n) => n.id === "t:7")?.view).toBe('"pet_store"."inventory"');
  });

  it("while the links still find the table by its id and its registered name", () => {
    const g = graph([term({ refs: [ALIASED], tables: [TABLES[1]] })]);
    const [aliased, plain, column] = ["t:7", "t:8", "c:7:qty"].map((id) =>
      g.nodes.find((n) => n.id === id)!,
    );
    expect(erdHref(aliased)).toBe("/tables?view=erd&objects=pet-store.get_inventory&table=7");
    expect(erdHref(plain)).toBe("/tables?view=erd&objects=pet-store.orders&table=8");
    expect(nodeHref(aliased)).toBe("/tables?table=7");
    expect(nodeHref(column)).toBe("/tables?table=7&section=columns&column=qty");
  });
});

describe("a product's members", () => {
  const product: ProductRow = {
    id: "p1",
    name: "Pets",
    domainId: "pet-store",
    status: "active",
    dataProductTables: [
      {
        registeredTable: {
          ...TABLES[0],
          tableColumns: [
            { columnName: "qty", alias: "quantity", columnKey: "7:qty" },
            { columnName: "sku", alias: null, columnKey: "7:sku" },
          ],
          profileResults: [
            { id: 70, tableName: "get_inventory_profile", alias: "inventory_profile" },
            { id: 71, tableName: "sku_profile", alias: null },
          ],
          relationshipsOut: [
            { id: "r1", cypherType: "HOLDS", targetTable: { ...TABLES[0], id: 9 } },
          ],
        },
      },
      {
        registeredTable: {
          id: 6,
          domainId: "pet-store",
          tableName: "get_inventory_dq",
          alias: "inventory_check",
          dqContract: "{}",
          checks: { id: 7 },
        },
      },
    ],
  } as unknown as ProductRow;
  const g = productMapGraph([], [], [product]);

  it.each([
    ["t:7", "pet-store.inventory"],
    ["c:7:qty", "inventory.quantity"],
    ["c:7:sku", "inventory.sku"],
    ["r:70", "inventory_profile"],
    ["r:71", "sku_profile"],
    ["k:6", "pet-store.inventory_check"],
  ])("%s is %s", (id, name) => {
    expect(label(g, id)).toBe(name);
  });
});

describe("a table's columns, asked for", () => {
  it("are named as the rest are", () => {
    const g = withTableColumns(glossaryGraph([term({ tables: TABLES })], []), [
      {
        ...TABLES[0],
        tableColumns: [
          { columnName: "qty", alias: "quantity", columnKey: "7:qty" },
          { columnName: "sku", alias: null, columnKey: "7:sku" },
        ],
      },
    ]);
    expect(label(g, "c:7:qty")).toBe("inventory.quantity");
    expect(label(g, "c:7:sku")).toBe("inventory.sku");
  });
});

describe("a product's input", () => {
  const input = {
    relation: "pet_store.get_inventory",
    kind: "source_table" as const,
    table_id: 7,
    domain_id: "pet-store",
    table_name: "get_inventory",
    alias: "inventory",
    product_ids: [],
    source_id: null,
    source_type: null,
    source_schema: null,
    source_table: null,
  };
  it("is named by its alias, else its name", () => {
    expect(inputLabel(input)).toBe("pet-store.inventory");
    expect(inputLabel({ ...input, alias: null })).toBe("pet-store.get_inventory");
  });
});

describe("the reads ask for the aliases", () => {
  it("with each ref and each class table, and with a table's columns", () => {
    const q = ontologyQuery(reader(), {
      layers: new Set(["ontology", "domains", "columns", "data"] as const),
      search: [],
      hiddenStatuses: [],
      edgeTypes: [],
      domains: [],
      orphans: true,
      tags: [],
      sensitivities: [],
      focus: null,
      depth: 2,
    }) as string;
    expect(q).toMatch(/\btableAlias\b/);
    expect(q).toMatch(/\bcolumnAlias\b/);
    expect(q).toMatch(/\balias\b/);
    expect((tableColumnsQuery(reader(), "t:7") as string).match(/\balias\b/g)).toHaveLength(2);
  });
});
