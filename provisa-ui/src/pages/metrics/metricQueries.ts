// Copyright (c) 2026 Kenneth Stott
// Canary: d954345b-95b7-46aa-904d-0cadca26960f
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1319: a metric's query on each surface that serves it, as an Explore hand-off, at the grain
// and under the filter asked for. SQL reads it from the reserved metrics schema, naming each
// dimension and the value (REQ-1317: compiler/metric_expand.py metric_semantic_sql, the one
// builder the server's own surfaces share). Cypher, GraphQL, REST, gRPC and JSON:API call the
// system command provisa.query_metric(metric, dimensions, filters) (REQ-1008:
// core/system_commands.yaml), each as that surface calls a command (commandQueries.ts); gRPC names
// it by its GraphQL binding (grpc/server.py CallCommand). The Explore MCP chat has no metric tool,
// so MCP asks it to run the SQL read with run_sql (api/mcp/chat.py). SPARQL is not offered: the
// command is excluded from it and its vocabulary holds no metric. OData is not offered: it serves
// no aggregate ($apply is refused, api/odata/query.py).
//
// REQ-2376 (amended 2026-12-03): each query names what it reaches -- the metric, each dimension
// and the value -- and none reads a wildcard.

import type { ActionArg } from "../../api/actions";
import type { MetaReader } from "../../api/metaGraph";
import {
  COMMAND_SURFACES,
  commandQueryLink,
  commandSurfaces,
  type ArgValue,
  type CommandCall,
  type CommandSurface,
  type McpAsk,
  type ServedCommand,
} from "../../components/commands/commandQueries";
import type { QueryLink } from "../../components/relationships/relationshipQueries";
import { explorerHandoff } from "../../lib/explorerHandoff";

/** The system command a metric is evaluated by (core/system_commands.yaml). */
export const QUERY_METRIC = "provisa.query_metric";
/** Its GraphQL binding: the name gRPC calls it by (grpc/server.py command_named "graphql"). */
export const QUERY_METRIC_GRAPHQL = "provisa_query_metric";
/** The Explore MCP chat's tool that runs a SQL read (api/mcp/chat.py _TOOLS). */
export const RUN_SQL_TOOL = "run_sql";
/** The reserved schema a metric is read from in SQL (compiler/metric_expand.py METRICS_SCHEMA). */
export const METRICS_SCHEMA = "metrics";

/** The surfaces a metric is offered on. */
export type MetricSurface = CommandSurface;

/** The grain and filter a metric is read at: the dimensions it is grouped by (none: one
 *  grand-total row) and a SQL boolean condition (null: none). */
export interface MetricRead {
  dimensions: string[];
  filters: string | null;
}

/** What the Query it line asks before it opens a metric's query: its grain and filter, both
 *  optional (provisa.query_metric's dimensions and filters, by their declared defaults). */
export const METRIC_READ_ARGUMENTS: ActionArg[] = [
  { name: "dimensions", type: "text", default: "" },
  { name: "filters", type: "text", default: null },
];

/** provisa.query_metric as its call is written (core/system_commands.yaml). */
const QUERY_METRIC_CALL: CommandCall = {
  name: QUERY_METRIC,
  kind: "query",
  arguments: [{ name: "metric", type: "text" }, ...METRIC_READ_ARGUMENTS],
};

/** The grain and filter the arguments form gave: the dimensions as comma-separated names
 *  (provisa/api/metric_commands.py dimension_names), the filter as written. */
export function metricRead(values: Record<string, ArgValue>): MetricRead {
  const text = (name: string): string | null => {
    const v = values[name];
    return v && v.kind === "scalar" && typeof v.value === "string" ? v.value : null;
  };
  const dimensions = (text("dimensions") ?? "")
    .split(",")
    .map((d) => d.trim())
    .filter((d) => d !== "");
  return { dimensions, filters: text("filters") };
}

/** The metric's SQL read: its dimensions and value from its relation in the metrics schema,
 *  grouped by the dimensions, as compiler/metric_expand.py metric_semantic_sql writes it. */
export function metricSql(metric: string, read: MetricRead): string {
  const where = read.filters ? ` WHERE ${read.filters}` : "";
  if (read.dimensions.length === 0) return `SELECT value FROM ${METRICS_SCHEMA}.${metric}${where}`;
  const dims = read.dimensions.join(", ");
  return `SELECT ${dims}, value FROM ${METRICS_SCHEMA}.${metric}${where} GROUP BY ${dims}`;
}

/** The surfaces the metric is offered on, in the order a command's are drawn: SQL and MCP
 *  wherever the role reads the metric (every metric the list shows it), the others where the
 *  role is served provisa.query_metric on them (commandSurfaces). */
export function metricSurfaces(
  served: ServedCommand | null,
  reader: MetaReader | null,
): MetricSurface[] {
  const command = new Set<CommandSurface>(commandSurfaces(served, reader));
  return COMMAND_SURFACES.filter((s) => s === "sql" || s === "mcp" || command.has(s));
}

/** provisa.query_metric's arguments for ``metric`` at ``read``: the dimensions always (a Cypher
 *  call binds them by position), the filter where one is given. */
function commandValues(metric: string, read: MetricRead): Record<string, ArgValue> {
  const values: Record<string, ArgValue> = {
    metric: { kind: "scalar", value: metric },
    dimensions: { kind: "scalar", value: read.dimensions.join(",") },
  };
  if (read.filters !== null) values.filters = { kind: "scalar", value: read.filters };
  return values;
}

/** ``metric`` read at ``read`` on ``surface``, as an Explore hand-off run at once. ``served`` is
 *  provisa.query_metric as the role is served it, needed on every surface but SQL and MCP;
 *  ``mcpAsk`` words the MCP chat's request. */
export function metricQueryLink(
  surface: MetricSurface,
  metric: string,
  served: ServedCommand | null,
  reader: MetaReader | null,
  read: MetricRead,
  mcpAsk: McpAsk,
): QueryLink {
  if (surface === "sql") {
    return { to: "/sql", state: explorerHandoff("/sql", { sql: metricSql(metric, read) }, null) };
  }
  if (surface === "mcp") {
    const ask = mcpAsk(RUN_SQL_TOOL, JSON.stringify({ sql: metricSql(metric, read) }));
    return { to: "/explore", state: { mcpQuestion: ask } };
  }
  if (served === null) throw new Error(`${QUERY_METRIC} is not served on ${surface}`);
  const values = commandValues(metric, read);
  if (surface === "grpc") {
    const args = Object.fromEntries(
      Object.entries(values).map(([n, v]) => [n, v.kind === "scalar" ? v.value : v.text]),
    );
    return {
      to: "/grpc",
      state: {
        grpcCommand: QUERY_METRIC_GRAPHQL,
        grpcBody: { name: QUERY_METRIC_GRAPHQL, args },
        autoRun: true,
      },
    };
  }
  return commandQueryLink(surface, QUERY_METRIC_CALL, served, reader, values, mcpAsk);
}
