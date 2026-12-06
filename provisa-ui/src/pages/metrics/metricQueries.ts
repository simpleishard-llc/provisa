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
// so MCP asks it to run the SQL read with run_sql (api/mcp/chat.py). GraphQL is the metric's SQL
// converted to GraphQL (REQ-2377: POST /data/sql/convert, the one converter the SQL explorer's
// Convert to API uses), not the command call: offered where that conversion exists -- the fact
// serves its aggregates (and group-by, for a grain) on GraphQL -- and not otherwise. SPARQL is
// not offered: the
// command is excluded from it and its vocabulary holds no metric. OData is not offered: it serves
// no aggregate ($apply is refused, api/odata/query.py).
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
import type { QueryLink } from "../../components/relationships/relationshipQueries";
import { explorerHandoff } from "../../lib/explorerHandoff";

/** The system command a metric is evaluated by (core/system_commands.yaml). */
export const QUERY_METRIC = "provisa.query_metric";
/** The Explore MCP chat's tool that runs a SQL read (api/mcp/chat.py _TOOLS). */
export const RUN_SQL_TOOL = "run_sql";
/** The reserved schema a metric is read from in SQL (compiler/metric_expand.py METRICS_SCHEMA). */
export const METRICS_SCHEMA = "metrics";

/** The surfaces a metric is offered on: a command's, GraphQL among them only as the metric's SQL
 *  converted to GraphQL (REQ-2377). */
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
 *  wherever the role reads the metric (every metric the list shows it), GraphQL where its SQL
 *  converts to GraphQL (``graphql``, the converted query; null where it has none), the others
 *  where the role is served provisa.query_metric on them (commandSurfaces). */
export function metricSurfaces(
  served: ServedCommand | null,
  reader: MetaReader | null,
  graphql: string | null,
): MetricSurface[] {
  const command = new Set<CommandSurface>(commandSurfaces(served, reader));
  return COMMAND_SURFACES.filter((s) =>
    s === "graphql" ? graphql !== null : s === "sql" || s === "mcp" || command.has(s),
  );
}

/** ``metric`` on ``surface`` grouped by ``dimensions`` (none: its grand total), as an Explore
 *  hand-off run at once. ``served`` is provisa.query_metric as the role is served it, needed on
 *  every surface but SQL, MCP and GraphQL; ``mcpAsk`` words the MCP chat's request; ``graphql``
 *  is the metric's SQL (metricSql of the same dimensions) converted to GraphQL, needed on
 *  GraphQL. */
export function metricQueryLink(
  surface: MetricSurface,
  metric: string,
  dimensions: readonly string[],
  served: ServedCommand | null,
  reader: MetaReader | null,
  mcpAsk: McpAsk,
  graphql: string | null,
): QueryLink {
  if (surface === "graphql") {
    if (graphql === null) throw new Error(`${metric} has no GraphQL equivalent`);
    return { to: "/query", state: explorerHandoff("/query", { query: graphql }, null) };
  }
  if (surface === "sql") {
    return {
      to: "/sql",
      state: explorerHandoff("/sql", { sql: metricSql(metric, dimensions) }, null),
    };
  }
  if (surface === "mcp") {
    const ask = mcpAsk(RUN_SQL_TOOL, JSON.stringify({ sql: metricSql(metric, dimensions) }));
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
      dimensions: { kind: "scalar", value: dimensions.join(",") },
    },
    mcpAsk,
  );
}
