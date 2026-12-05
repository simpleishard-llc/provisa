// Copyright (c) 2026 Kenneth Stott
// Canary: bd13fd91-5313-4665-a4af-ca81af09246e
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1319 (amended 2026-12-04): a metric's query on each surface that serves it, its grand total,
// opened at once with no arguments dialog. The examples are the ones the server compiles through each surface's translator
// (tests/fixtures/metric_query_examples.json, tests/unit/test_metric_query_examples.py).

import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it } from "vitest";
import { RoleSchema, type MetaReader } from "../../../api/metaGraph";
import type { ServedCommand } from "../../../components/commands/commandQueries";
import type { QueryLink } from "../../../components/relationships/relationshipQueries";
import {
  dimensionLabel,
  metricQueryLink,
  metricSql,
  metricSurfaces,
  type MetricSurface,
} from "../metricQueries";

interface Examples {
  metric: { name: string };
  mcp_ask: string;
  served: ServedCommand;
  links: Record<MetricSurface, QueryLink>;
  grouped: { dimensions: string[]; links: Record<MetricSurface, QueryLink> };
}

const EXAMPLES = JSON.parse(
  readFileSync(
    resolve(__dirname, "../../../../../tests/fixtures/metric_query_examples.json"),
    "utf8",
  ),
) as Examples;

const METRIC = EXAMPLES.metric.name;
const ASK = (tool: string, args: string) =>
  EXAMPLES.mcp_ask.replace("{{tool}}", tool).replace("{{args}}", args);

// The role's GraphQL schema: provisa.query_metric answers its rows as JSON, so it selects nothing.
const reader: MetaReader = {
  schema: new RoleSchema({
    __schema: {
      queryType: { name: "Query" },
      types: [
        {
          name: "Query",
          fields: [{ name: "m__provisaQueryMetric", type: { kind: "SCALAR", name: "JSON" } }],
        },
      ],
    },
  }),
  roots: new Map(),
};

describe("a metric's query on each surface", () => {
  it("is the grand-total example the server compiles", () => {
    const built = Object.fromEntries(
      metricSurfaces(EXAMPLES.served, reader, null).map((s) => [
        s,
        metricQueryLink(s, METRIC, [], EXAMPLES.served, reader, ASK, null),
      ]),
    );
    expect(built).toEqual(EXAMPLES.links);
  });

  it("is the grouped example the server compiles when a grain is picked (REQ-1319)", () => {
    const built = Object.fromEntries(
      metricSurfaces(EXAMPLES.served, reader, null).map((s) => [
        s,
        metricQueryLink(s, METRIC, EXAMPLES.grouped.dimensions, EXAMPLES.served, reader, ASK, null),
      ]),
    );
    expect(built).toEqual(EXAMPLES.grouped.links);
  });

  it("reads the metric's value alone in SQL, never a wildcard (REQ-2376)", () => {
    expect(metricSql(METRIC, [])).toBe(`SELECT value FROM metrics.${METRIC}`);
  });

  it("groups the SQL read by every dimension picked", () => {
    expect(metricSql(METRIC, ["dim_pet.species", "dim_pet.price"])).toBe(
      `SELECT dim_pet.species, dim_pet.price, value FROM metrics.${METRIC} ` +
        "GROUP BY dim_pet.species, dim_pet.price",
    );
  });

  it("is not offered on GraphQL where its SQL has no GraphQL equivalent (REQ-2377)", () => {
    // A metric's GraphQL query is its SQL converted to GraphQL, not the command call: though
    // provisa.query_metric is served on GraphQL, a metric whose SQL does not convert has no link.
    expect(reader.schema.rootType(EXAMPLES.served.graphql_field ?? "")).not.toBeNull();
    expect(metricSurfaces(EXAMPLES.served, reader, null)).toEqual([
      "cypher",
      "sql",
      "rest",
      "grpc",
      "jsonapi",
      "mcp",
    ]);
    expect(EXAMPLES.links).not.toHaveProperty("graphql");
  });

  it("is offered on GraphQL as its SQL converted to GraphQL where that exists (REQ-2377)", () => {
    const converted = "{ orders_aggregate { aggregate { sum { amount } } } }";
    expect(metricSurfaces(EXAMPLES.served, reader, converted)).toEqual([
      "cypher",
      "sql",
      "graphql",
      "rest",
      "grpc",
      "jsonapi",
      "mcp",
    ]);
    expect(metricQueryLink("graphql", METRIC, [], EXAMPLES.served, reader, ASK, converted)).toEqual(
      { to: "/query", state: { query: converted, autoRun: true } },
    );
    expect(() =>
      metricQueryLink("graphql", METRIC, [], EXAMPLES.served, reader, ASK, null),
    ).toThrow(/no GraphQL equivalent/);
  });

  it("is offered on SQL and MCP alone while the role is not served provisa.query_metric", () => {
    expect(metricSurfaces(null, reader, null)).toEqual(["sql", "mcp"]);
  });

  it("is not offered on GraphQL, gRPC, REST or JSON:API where its command has no field", () => {
    const noField: ServedCommand = {
      ...EXAMPLES.served,
      graphql_root: null,
      graphql_field: null,
      names: { ...EXAMPLES.served.names, rest: null, grpc: null },
    };
    expect(metricSurfaces(noField, reader, null)).toEqual(["cypher", "sql", "mcp"]);
  });

  it("calls provisa.query_metric on gRPC by the gRPC name it is served", () => {
    const renamed: ServedCommand = {
      ...EXAMPLES.served,
      names: { ...EXAMPLES.served.names, grpc: "served_grpc_name" },
    };
    const link = metricQueryLink("grpc", METRIC, [], renamed, reader, ASK, null);
    expect(link.state).toMatchObject({
      grpcCommand: "served_grpc_name",
      grpcBody: { name: "served_grpc_name" },
    });
  });
});

describe("dimensionLabel (REQ-1319, amended 2026-12-04)", () => {
  it("shows a table.column dimension as named", () => {
    expect(dimensionLabel("dim_pet.species")).toBe("dim_pet.species");
  });

  it("shows a role-playing dimension as its table and column beside its path", () => {
    expect(dimensionLabel("order_date.dim_date.year")).toBe("dim_date.year (order_date)");
    expect(dimensionLabel("ship_date.month_id.dim_month.month_name")).toBe(
      "dim_month.month_name (ship_date → month_id)",
    );
  });

  it("writes a role-playing dimension into SQL by its path name", () => {
    expect(metricSql("m", ["order_date.dim_date.year"])).toBe(
      "SELECT order_date.dim_date.year, value FROM metrics.m GROUP BY order_date.dim_date.year",
    );
  });
});
