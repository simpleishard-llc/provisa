// Copyright (c) 2026 Kenneth Stott
// Canary: bd13fd91-5313-4665-a4af-ca81af09246e
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1319: a metric's query on each surface that serves it, at the grain and under the filter
// asked for. The examples are the ones the server compiles through each surface's translator
// (tests/fixtures/metric_query_examples.json, tests/unit/test_metric_query_examples.py).

import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it } from "vitest";
import { RoleSchema, type MetaReader } from "../../../api/metaGraph";
import type { ServedCommand } from "../../../components/commands/commandQueries";
import type { QueryLink } from "../../../components/relationships/relationshipQueries";
import {
  metricQueryLink,
  metricRead,
  metricSql,
  metricSurfaces,
  type MetricRead,
  type MetricSurface,
} from "../metricQueries";

interface Examples {
  metric: { name: string };
  mcp_ask: string;
  served: ServedCommand;
  cases: { read: MetricRead; links: Record<MetricSurface, QueryLink> }[];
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
          fields: [{ name: "provisaQueryMetric", type: { kind: "SCALAR", name: "JSON" } }],
        },
      ],
    },
  }),
  roots: new Map(),
};

describe("a metric's query on each surface", () => {
  it.each(EXAMPLES.cases.map((c) => [JSON.stringify(c.read), c] as const))(
    "at %s is the example the server compiles",
    (_read, c) => {
      const built = Object.fromEntries(
        metricSurfaces(EXAMPLES.served, reader).map((s) => [
          s,
          metricQueryLink(s, METRIC, EXAMPLES.served, reader, c.read, ASK),
        ]),
      );
      expect(built).toEqual(c.links);
    },
  );

  it("names the dimensions and the value it reads, never a wildcard (REQ-2376)", () => {
    for (const c of EXAMPLES.cases) {
      const sql = metricSql(METRIC, c.read);
      expect(sql).not.toMatch(/\*/);
      expect(sql).toMatch(/\bvalue\b/);
      for (const d of c.read.dimensions) expect(sql).toContain(d);
    }
  });

  it("is offered on SQL and MCP alone while the role is not served provisa.query_metric", () => {
    expect(metricSurfaces(null, reader)).toEqual(["sql", "mcp"]);
  });

  it("is not offered on GraphQL, gRPC, REST or JSON:API where its command has no field", () => {
    const noField: ServedCommand = {
      ...EXAMPLES.served,
      graphql_root: null,
      graphql_field: null,
      names: { ...EXAMPLES.served.names, rest: null, grpc: null },
    };
    expect(metricSurfaces(noField, reader)).toEqual(["cypher", "sql", "mcp"]);
  });

  it("calls provisa.query_metric on gRPC by the gRPC name it is served", () => {
    const renamed: ServedCommand = {
      ...EXAMPLES.served,
      names: { ...EXAMPLES.served.names, grpc: "served_grpc_name" },
    };
    const link = metricQueryLink("grpc", METRIC, renamed, reader, EXAMPLES.cases[0].read, ASK);
    expect(link.state).toMatchObject({
      grpcCommand: "served_grpc_name",
      grpcBody: { name: "served_grpc_name" },
    });
  });
});

describe("the grain and filter the form gives", () => {
  it("reads the dimensions as comma-separated names and the filter as written", () => {
    expect(
      metricRead({
        dimensions: { kind: "scalar", value: " species , inquired_on ," },
        filters: { kind: "scalar", value: "species <> 'fish'" },
      }),
    ).toEqual({ dimensions: ["species", "inquired_on"], filters: "species <> 'fish'" });
  });

  it("is one grand-total row with no filter when neither is given", () => {
    expect(metricRead({})).toEqual({ dimensions: [], filters: null });
  });
});
