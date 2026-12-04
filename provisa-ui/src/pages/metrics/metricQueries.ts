// Copyright (c) 2026 Kenneth Stott
// Canary: d954345b-95b7-46aa-904d-0cadca26960f
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1319 (amended 2026-12-04): a metric's sample query on each surface that serves it, as an
// Explore hand-off opened at once with no arguments dialog: the metric's grand total. The reader
// adds dimensions and a filter in the explorer. SQL reads it from the reserved metrics schema
// (REQ-1317: compiler/metric_expand.py metric_semantic_sql, the one builder the server's own
// surfaces share). Cypher, REST, gRPC and JSON:API call the system command
// provisa.query_metric(metric, dimensions) with no dimensions (REQ-1008:
// core/system_commands.yaml), each as that surface calls a command (commandQueries.ts); gRPC names
// it by its served gRPC name, its GraphQL binding (grpc/server.py CallCommand). The Explore MCP chat has no metric tool,
// so MCP asks it to run the SQL read with run_sql (api/mcp/chat.py). GraphQL is not offered: a
// metric's GraphQL query is its SQL converted to GraphQL (REQ-2377), not the command call, and no
// SQL-to-GraphQL conversion exists yet. SPARQL is not offered: the
// command is excluded from it and its vocabulary holds no metric. OData is not offered: it serves
// no aggregate ($apply is refused, api/odata/query.py).
//
// REQ-2376 (amended 2026-12-03): each query names what it reaches -- the metric and the value --
// and none reads a wildcard.

import type { MetaReader } from "../../api/metaGraph";
import {
  COMMAND_SURFACES,
  commandQueryLink,
  commandSurfaces,
  type CommandCall,
  type CommandSurface,
  type McpAsk,
  type ServedCommand,
} from "../../components/commands/commandQueries";
import type { QueryLink } from "../../components/relationships/relationshipQueries";
import { explorerHandoff } from "../../lib/explorerHandoff";

/** The system command a metric is evaluated by (core/system_commands.yaml). */
export const QUERY_METRIC = "provisa.query_metric";
/** The Explore MCP chat's tool that runs a SQL read (api/mcp/chat.py _TOOLS). */
export const RUN_SQL_TOOL = "run_sql";
/** The reserved schema a metric is read from in SQL (compiler/metric_expand.py METRICS_SCHEMA). */
export const METRICS_SCHEMA = "metrics";

/** The surfaces a metric is offered on: a command's, without GraphQL (REQ-2377: a metric's
 *  GraphQL query is its SQL converted to GraphQL, which no conversion builds yet). */
export type MetricSurface = Exclude<CommandSurface, "graphql">;

/** provisa.query_metric as its call is written (core/system_commands.yaml): the grand total
 *  names the metric and no dimensions (a Cypher call binds them by position). */
const QUERY_METRIC_CALL: CommandCall = {
  name: QUERY_METRIC,
  kind: "query",
  arguments: [
    { name: "metric", type: "text" },
    { name: "dimensions", type: "text", default: "" },
  ],
};

/** The metric's SQL read: its grand total from its relation in the metrics schema, as
 *  compiler/metric_expand.py metric_semantic_sql writes it with no dimensions. */
export function metricSql(metric: string): string {
  return `SELECT value FROM ${METRICS_SCHEMA}.${metric}`;
}

const isMetricSurface = (s: CommandSurface): s is MetricSurface => s !== "graphql";

/** The surfaces the metric is offered on, in the order a command's are drawn: SQL and MCP
 *  wherever the role reads the metric (every metric the list shows it), the others but GraphQL
 *  where the role is served provisa.query_metric on them (commandSurfaces). */
export function metricSurfaces(
  served: ServedCommand | null,
  reader: MetaReader | null,
): MetricSurface[] {
  const command = new Set<CommandSurface>(commandSurfaces(served, reader));
  return COMMAND_SURFACES.filter(isMetricSurface).filter(
    (s) => s === "sql" || s === "mcp" || command.has(s),
  );
}

/** ``metric``'s grand total on ``surface``, as an Explore hand-off run at once. ``served`` is
 *  provisa.query_metric as the role is served it, needed on every surface but SQL and MCP;
 *  ``mcpAsk`` words the MCP chat's request. */
export function metricQueryLink(
  surface: MetricSurface,
  metric: string,
  served: ServedCommand | null,
  reader: MetaReader | null,
  mcpAsk: McpAsk,
): QueryLink {
  if (surface === "sql") {
    return { to: "/sql", state: explorerHandoff("/sql", { sql: metricSql(metric) }, null) };
  }
  if (surface === "mcp") {
    const ask = mcpAsk(RUN_SQL_TOOL, JSON.stringify({ sql: metricSql(metric) }));
    return { to: "/explore", state: { mcpQuestion: ask } };
  }
  if (served === null) throw new Error(`${QUERY_METRIC} is not served on ${surface}`);
  return commandQueryLink(
    surface,
    QUERY_METRIC_CALL,
    served,
    reader,
    {
      metric: { kind: "scalar", value: metric },
      dimensions: { kind: "scalar", value: "" },
    },
    mcpAsk,
  );
}
