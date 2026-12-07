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
// surfaces share). Cypher, GraphQL, REST, gRPC and JSON:API call the system command
// provisa.query_metric(metric, dimensions) with no dimensions (REQ-1008:
// core/system_commands.yaml), each as that surface calls a command (commandQueries.ts); gRPC names
// it by its served gRPC name, its GraphQL binding (grpc/server.py CallCommand). The Explore MCP
// chat has no metric tool, so MCP asks it to run the SQL read with run_sql (api/mcp/chat.py), as
// every Query it row's MCP link does (relationshipQueries.ts sqlMcpLink). SPARQL is not offered:
// the command is excluded from it and its vocabulary holds no metric. OData is not offered: it
// serves no aggregate ($apply is refused, api/odata/query.py).
//
// GraphQL has one rule (REQ-1319, amended 2026-12-05, which supersedes the 2026-12-04 amendments
// making it the metric's SQL converted to GraphQL by REQ-2377's POST /data/sql/convert): it is the
// call of provisa.query_metric's served GraphQL field, offered wherever the role is served that
// field -- the binding its REST, gRPC and JSON:API links are built on, so none of them is offered
// while GraphQL is not. The REQ-2377 conversion is not consulted: offering the link by the field
// while taking its query from the conversion would leave a metric the conversion cannot express
// with a link and no query, a second path this module does not take.
//
// Beside the grand total, an optional grain (REQ-1319, amended 2026-12-04): the same query grouped
// by dimensions the reader picks from the metric's dimensions as the server states them
// (Metric.dimensions, compiler/metric_dimensions.py), on SQL SELECT <dims>, value FROM
// metrics.<metric> GROUP BY <dims>, on the command surfaces provisa.query_metric's dimensions.
// Choosing none is the grand total.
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
import { sqlMcpLink, type QueryLink } from "../../components/relationships/relationshipQueries";
import { explorerHandoff } from "../../lib/explorerHandoff";

/** The system command a metric is evaluated by (core/system_commands.yaml). */
export const QUERY_METRIC = "provisa.query_metric";
/** The reserved schema a metric is read from in SQL (compiler/metric_expand.py METRICS_SCHEMA). */
export const METRICS_SCHEMA = "metrics";

/** The surfaces a metric is offered on: a command's. */
export type MetricSurface = CommandSurface;

/** provisa.query_metric as its call is written (core/system_commands.yaml): the metric and its
 *  dimensions, comma-separated (a Cypher call binds them by position). */
const QUERY_METRIC_CALL: CommandCall = {
  name: QUERY_METRIC,
  kind: "query",
  arguments: [
    { name: "metric", type: "text" },
    { name: "dimensions", type: "text", default: "" },
  ],
};

/** A dimension as a reader reads it in a picker (REQ-1319, amended 2026-12-04): ``table.column``
 *  as named, and a role-playing dimension, named by its path (``order_date.dim_date.year``), as its
 *  table and column with the path's foreign keys beside them (``dim_date.year (order_date)``). The
 *  value a query sends stays the name. */
export function dimensionLabel(dimension: string): string {
  const parts = dimension.split(".");
  if (parts.length <= 2) return dimension;
  const [table, column] = parts.slice(-2);
  return `${table}.${column} (${parts.slice(0, -2).join(" → ")})`;
}

/** The metric's SQL read from its relation in the metrics schema, grouped by ``dimensions``
 *  (each table.column or a role-playing dimension's path.table.column, none for the grand total), as compiler/metric_expand.py
 *  metric_semantic_sql writes it. */
export function metricSql(metric: string, dimensions: readonly string[]): string {
  if (dimensions.length === 0) return `SELECT value FROM ${METRICS_SCHEMA}.${metric}`;
  const dims = dimensions.join(", ");
  return `SELECT ${dims}, value FROM ${METRICS_SCHEMA}.${metric} GROUP BY ${dims}`;
}

/** The surfaces the metric is offered on, in the order a command's are drawn: SQL and MCP
 *  wherever the role reads the metric (every metric the list shows it), the others, GraphQL
 *  among them, where the role is served provisa.query_metric on them (commandSurfaces). */
export function metricSurfaces(
  served: ServedCommand | null,
  reader: MetaReader | null,
): MetricSurface[] {
  const command = new Set<CommandSurface>(commandSurfaces(served, reader));
  return COMMAND_SURFACES.filter((s) => s === "sql" || s === "mcp" || command.has(s));
}

/** ``metric`` on ``surface`` grouped by ``dimensions`` (none: its grand total), as an Explore
 *  hand-off run at once. ``served`` is provisa.query_metric as the role is served it, needed on
 *  every surface but SQL and MCP; ``mcpAsk`` words the MCP chat's request. */
export function metricQueryLink(
  surface: MetricSurface,
  metric: string,
  dimensions: readonly string[],
  served: ServedCommand | null,
  reader: MetaReader | null,
  mcpAsk: McpAsk,
): QueryLink {
  if (surface === "sql") {
    return {
      to: "/sql",
      state: explorerHandoff("/sql", { sql: metricSql(metric, dimensions) }, null),
    };
  }
  if (surface === "mcp") return sqlMcpLink(metricSql(metric, dimensions), mcpAsk, null);
  if (served === null) throw new Error(`${QUERY_METRIC} is not served on ${surface}`);
  return commandQueryLink(
    surface,
    QUERY_METRIC_CALL,
    served,
    reader,
    {
      metric: { kind: "scalar", value: metric },
      dimensions: { kind: "scalar", value: dimensions.join(",") },
    },
    mcpAsk,
  );
}
