// Copyright (c) 2026 Kenneth Stott
// Canary: 4f1d8a62-93c7-4b0e-b5a8-2e6c71d09f34
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2252 (amended 2026-11-29): a table's Query it line offers SPARQL wherever it offers Cypher,
// and OData, each by the names the role is served; REQ-1319 (amended 2026-12-05): and MCP.

import { describe, expect, it } from "vitest";
import {
  tableAggregateLinks,
  tableAggregateSparql,
  tableOData,
  tableQueryLinks,
  tableSparql,
  type AggregateQueryTable,
  type TableQueryRef,
} from "../tableQueries";
import {
  CUSTOMERS,
  GRAPH,
  ODATA,
  ORDERS,
  TAGS,
  VOCABULARY,
  reader,
} from "./relationshipQueryFixtures";

/** The MCP chat's request, as commandQuery.mcpAsk words it in English. */
const ASK = (tool: string, args: string) => `Call the ${tool} tool with these arguments: ${args}`;

const orders: TableQueryRef = {
  ...ORDERS,
  columns: [
    { columnName: "id", alias: null, nativeFilterType: null },
    { columnName: "customer_id", alias: null, nativeFilterType: null },
  ],
};

const all = { reader: reader(), graph: GRAPH, vocabulary: VOCABULARY, odata: ODATA };

describe("SPARQL", () => {
  // The vocabulary names the labels its classes type by node key (the table's GraphQL type,
  // SalesOrders), never by the Cypher label the graph schema serves (Orders).
  it("reads the table's class, found by its node key", () => {
    expect(tableSparql(orders, reader(), VOCABULARY)).toContain("?s a sales:orders . ?s ?p ?o .");
  });

  it("is none when the role is not served the table", () => {
    const r = reader();
    expect(tableSparql(orders, { ...r, roots: new Map() }, VOCABULARY)).toBeNull();
  });

  it("counts per value of the group column by its column predicate", () => {
    const agg: AggregateQueryTable = {
      ...ORDERS,
      enableGroupBy: true,
      columns: [
        { columnName: "id", computedSqlAlias: "id", isPrimaryKey: true },
        { columnName: "customer_id", computedSqlAlias: "customer_id", isPrimaryKey: false },
      ],
    };
    expect(tableAggregateSparql(agg, GRAPH, reader(), VOCABULARY)).toContain(
      "?s a sales:orders . ?s orders:customerId ?v .",
    );
  });
});

describe("OData", () => {
  it("reads the table's entity set, named by its root field", () => {
    expect(tableOData(orders, reader(), ODATA)).toBe("/data/odata/sales__orders?$top=25");
  });

  it("is none when the role's $metadata has no entity set of the table", () => {
    expect(tableOData({ ...TAGS }, reader(), ODATA)).toBeNull();
  });
});

describe("tableQueryLinks", () => {
  it("offers SPARQL and OData beside the other surfaces, in order", () => {
    const links = tableQueryLinks(orders, all, ASK);
    expect(links.map((l) => l.surface)).toEqual([
      "cypher",
      "sql",
      "sparql",
      "graphql",
      "rest",
      "grpc",
      "jsonapi",
      "odata",
      "mcp",
    ]);
    expect(links[7].link).toEqual({
      to: "/odata",
      state: { odataUrl: "/data/odata/sales__orders?$top=25", autoRun: true },
    });
  });

  it("offers MCP asking the chat to run the table's SQL read with run_sql (REQ-1319)", () => {
    // Amended 2026-12-05: MCP on every Query it row, the SQL link's own query.
    const links = tableQueryLinks(orders, all, ASK);
    const sql = links.find((l) => l.surface === "sql")?.link.state.sql;
    expect(sql).toBe('select * from "sales"."orders" limit 25');
    expect(links.find((l) => l.surface === "mcp")?.link).toEqual({
      to: "/explore",
      state: { mcpQuestion: ASK("run_sql", JSON.stringify({ sql })) },
    });
  });

  it("offers MCP on the aggregate links, asking to run the aggregate SQL (REQ-1319)", () => {
    const agg: AggregateQueryTable = { ...ORDERS, enableGroupBy: false, columns: [] };
    expect(tableAggregateLinks(agg, all, ASK).find((l) => l.surface === "mcp")?.link).toEqual({
      to: "/explore",
      state: {
        mcpQuestion: ASK(
          "run_sql",
          JSON.stringify({ sql: 'select count(*) from "sales"."orders"' }),
        ),
      },
    });
  });

  it("offers SPARQL for an aliased table by its node key", () => {
    const clients: TableQueryRef = { ...CUSTOMERS, columns: [] };
    const sparql = tableQueryLinks(clients, all, ASK).find((l) => l.surface === "sparql");
    expect(sparql?.link.state.query).toContain("?s a sales:clients .");
  });

  it("leaves OData out of the aggregate links", () => {
    const agg: AggregateQueryTable = { ...ORDERS, enableGroupBy: false, columns: [] };
    expect(tableAggregateLinks(agg, all, ASK).map((l) => l.surface)).not.toContain("odata");
  });
});
