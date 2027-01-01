// Copyright (c) 2026 Kenneth Stott
// Canary: 7c2e94a1-5b38-4d0f-a6e1-9f3b82c4d517
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2252 (Amended 2026-11-18): a table's query on every surface it is exposed on, as an Explore
// hand-off run at once: Cypher matches its node label, SQL selects from it, SPARQL reads the
// triples of its class's subjects, GraphQL reads its columns from its root field, REST reads its
// root, gRPC calls its Query method, JSON:API reads its resources, and OData reads its entity set
// (amended 2026-11-29). Each by the names the acting role is served and with a row limit; a surface
// that does not serve the table to the role has no query. MCP asks the Explore MCP chat to run the
// SQL query with run_sql, wherever SQL is offered (REQ-1319, amended 2026-12-05: MCP on every
// Query it row).
//
// A parameterized table's query carries each of its parameters (REQ-1986), in the syntax its
// surface takes them: a condition on its plain name in Cypher (REQ-2518) and on its ``_nf_`` column
// in SQL, a root-field argument in GraphQL, the ``params`` object in REST, JSON:API and gRPC. The
// model records no default for a parameter, so each carries a placeholder to fill in, and the
// query opens without running.

import { rootKey, type MetaReader } from "../../api/metaGraph";
import { modelTableName, quoteIdent, tableSqlRef } from "../../naming";
import { parameterName } from "../nativeParams";
import { explorerHandoff, type ExplorerHold } from "../../lib/explorerHandoff";
import type { McpAsk } from "../commands/commandQueries";
import { allPrefixes, compactIri, withUsedPrefixes, type SparqlVocabulary } from "../graph/sparql";
import { grpcExample, grpcMethod } from "../../pages/data-products/tableExamples";
import { SERVICE_ROOT } from "../../api/odata";
import type { ODataEntitySet } from "../../pages/odata/metadata";
import { buildQueryUrl, EMPTY_QUERY } from "../../pages/odata/queryUrl";
import {
  RELATIONSHIP_QUERY_LIMIT,
  RELATIONSHIP_SURFACES,
  sqlMcpLink,
  type GraphSchemaDoc,
  type QueryLink,
  type RelationshipQueryTable,
  type RelationshipSurface,
  type RelationshipSurfaces,
} from "./relationshipQueries";

const LIMIT = RELATIONSHIP_QUERY_LIMIT;

/** A table's column as its queries read it: a parameter where it has a native-filter type. */
export interface QueryColumn {
  columnName: string;
  alias: string | null;
  nativeFilterType: string | null;
}

/** A table as its queries are built from it: its names and its columns. */
export interface TableQueryRef extends RelationshipQueryTable {
  columns: QueryColumn[];
}

const parametersOf = (tb: TableQueryRef): QueryColumn[] =>
  tb.columns.filter((c) => c.nativeFilterType);

/** The value a query carries for a parameter: a placeholder naming it, to be filled in. */
export const parameterPlaceholder = (name: string): string => `<${name}>`;

const sqlText = (v: string) => `'${v.replace(/'/g, "''")}'`;
const cypherText = (v: string) => `'${v.replace(/\\/g, "\\\\").replace(/'/g, "\\'")}'`;

/** The ``params`` object REST, JSON:API and gRPC take: each parameter by its name. */
function paramsObject(tb: TableQueryRef): Record<string, string> {
  return Object.fromEntries(
    parametersOf(tb).map((c) => [parameterName(c), parameterPlaceholder(parameterName(c))]),
  );
}

// The root field's own arguments; a parameter named as one is offered as ``_<name>``
// (provisa/compiler/schema_gen.py _build_native_filter_args).
const FIELD_ARGUMENTS = ["where", "order_by", "limit", "offset", "distinct_on", "by", "having"];

/** The table's node label in the role's graph schema; null when it is not served in Cypher. */
const labelOf = (tb: RelationshipQueryTable, graph: GraphSchemaDoc): string | null =>
  graph.node_labels.find((n) => Number(n.table_id) === tb.id)?.label ?? null;

/** The table's root field in the role's GraphQL schema; null when the role is not served it. */
const rootOf = (tb: RelationshipQueryTable, reader: MetaReader): string | null =>
  reader.roots.get(rootKey(tb.domainId, tb.tableName)) ?? null;

/** The table's node key in the role's label map, which the SPARQL vocabulary names its classes'
 * labels and its predicates' labels by (provisa/sparql_query/vocabulary.py build_vocabulary): the
 * type its root field answers with, since the label map keys each node by its table's GraphQL type
 * name (provisa/gql/label_map.py, provisa/compiler/schema_gen.py); null when the role is not
 * served the table. */
function nodeKeyOf(tb: RelationshipQueryTable, reader: MetaReader): string | null {
  const root = rootOf(tb, reader);
  return root === null ? null : reader.schema.rootType(root);
}

/** The vocabulary's own class of the table; null when it serves none to the role. */
export function tableClassOf(
  tb: RelationshipQueryTable,
  reader: MetaReader,
  vocabulary: SparqlVocabulary,
): { key: string; iri: string } | null {
  const key = nodeKeyOf(tb, reader);
  if (key === null) return null;
  const cls = vocabulary.classes.find((c) => c.kind === "table" && c.labels.includes(key));
  return cls ? { key, iri: cls.iri } : null;
}

export function tableCypher(tb: RelationshipQueryTable, graph: GraphSchemaDoc): string | null {
  const node = graph.node_labels.find((n) => Number(n.table_id) === tb.id);
  if (!node) return null;
  const conditions = node.native_filter_columns.map(
    (p) => `n.${p.name} = ${cypherText(parameterPlaceholder(p.name))}`,
  );
  const where = conditions.length > 0 ? ` WHERE ${conditions.join(" AND ")}` : "";
  return `MATCH (n:${node.label})${where} RETURN n LIMIT ${LIMIT}`;
}

export function tableSparql(
  tb: RelationshipQueryTable,
  reader: MetaReader,
  vocabulary: SparqlVocabulary,
): string | null {
  const cls = tableClassOf(tb, reader, vocabulary);
  if (cls === null) return null;
  const namespaces = allPrefixes(vocabulary);
  const body = `SELECT * WHERE {\n  ?s a ${compactIri(cls.iri, namespaces)} . ?s ?p ?o .\n}\nLIMIT ${LIMIT}`;
  return withUsedPrefixes(body, namespaces);
}

export function tableSql(tb: TableQueryRef, reader: MetaReader): string | null {
  if (rootOf(tb, reader) === null) return null;
  // Each parameter as the governed read binds it: a condition on its column (nativeParams
  // buildParamWhere).
  const conditions = parametersOf(tb).map(
    (c) =>
      `${quoteIdent(c.alias || c.columnName)} = ${sqlText(parameterPlaceholder(parameterName(c)))}`,
  );
  const where = conditions.length > 0 ? ` where ${conditions.join(" and ")}` : "";
  return `select * from ${tableSqlRef(tb)}${where} limit ${LIMIT}`;
}

/** A parameter's argument on the table's root field: its alias where it has one, else its name,
 * and ``_<name>`` where that is one of the field's own arguments or columns. */
function graphqlArgument(c: QueryColumn, columns: string[]): string {
  const given = parameterName({ columnName: c.alias || c.columnName });
  return FIELD_ARGUMENTS.includes(given) || columns.includes(given) ? `_${given}` : given;
}

export function tableGraphql(tb: TableQueryRef, reader: MetaReader): string | null {
  const root = rootOf(tb, reader);
  const type = root ? reader.schema.rootType(root) : null;
  if (!root || !type) return null;
  const columns = reader.schema.scalars(type);
  if (columns.length === 0) return null;
  const args = [
    `limit: ${LIMIT}`,
    ...parametersOf(tb).map(
      (c) =>
        `${graphqlArgument(c, columns)}: ${JSON.stringify(parameterPlaceholder(parameterName(c)))}`,
    ),
  ];
  return `{ ${root}(${args.join(", ")}) { ${columns.join(" ")} } }`;
}

/** The query string REST and JSON:API read the table with: its row limit, and its parameters as
 * one ``params`` object. */
function readQuery(tb: TableQueryRef, limitKey: string): string {
  const query = new URLSearchParams({ [limitKey]: String(LIMIT) });
  if (parametersOf(tb).length > 0) query.set("params", JSON.stringify(paramsObject(tb)));
  return query.toString();
}

export function tableRest(tb: TableQueryRef, reader: MetaReader): string | null {
  const root = rootOf(tb, reader);
  return root === null
    ? null
    : `GET /data/rest/${tb.domainId}/${modelTableName(tb)}?${readQuery(tb, "limit")}`;
}

export function tableJsonApi(tb: TableQueryRef, reader: MetaReader): string | null {
  if (rootOf(tb, reader) === null) return null;
  return `/data/jsonapi/${tb.domainId}/${modelTableName(tb)}?${readQuery(tb, "page[size]")}`;
}

/** OData: the table's entity set, named by its root field as the role's $metadata serves it
 * (provisa/api/odata/model.py); null when the role is not served the set, a table read only with
 * parameters it must be given among them. */
export function tableOData(
  tb: RelationshipQueryTable,
  reader: MetaReader,
  odata: ODataEntitySet[],
): string | null {
  const root = rootOf(tb, reader);
  const set = root === null ? undefined : odata.find((s) => s.name === root);
  return set ? buildQueryUrl(SERVICE_ROOT, set.name, { ...EMPTY_QUERY, top: LIMIT }) : null;
}

export function tableGrpc(tb: TableQueryRef, reader: MetaReader): QueryLink | null {
  const call = grpcExample(reader, tb);
  if (call === null) return null;
  const grpcBody =
    parametersOf(tb).length > 0 ? { limit: LIMIT, params: paramsObject(tb) } : { limit: LIMIT };
  return {
    to: "/grpc",
    state: { ...call.state, grpcBody, autoRun: parametersOf(tb).length === 0 },
  };
}

/** Each surface's query of ``tb`` as an Explore hand-off, in the order the relationship links
 * show them, run at once unless it carries parameters to fill in; a surface the role is not
 * served the table on is left out. ``mcpAsk`` words the MCP chat's request. */
export function tableQueryLinks(
  tb: TableQueryRef,
  surfaces: RelationshipSurfaces,
  mcpAsk: McpAsk,
): { surface: RelationshipSurface; link: QueryLink }[] {
  const { reader, graph, vocabulary, odata } = surfaces;
  // A query carrying the table's parameter placeholders opens unrun for the user to fill them
  // (REQ-1159, REQ-2252).
  const params = parametersOf(tb).length > 0 ? "parameters" : null;
  const run = (
    to: string,
    key: string,
    text: string | null,
    hold: ExplorerHold | null = params,
  ): QueryLink | null =>
    text === null ? null : { to, state: explorerHandoff(to, { [key]: text }, hold) };
  const sql = reader ? tableSql(tb, reader) : null;
  const built: Record<RelationshipSurface, QueryLink | null> = {
    cypher: graph ? run("/graph", "query", tableCypher(tb, graph)) : null,
    sql: run("/sql", "sql", sql),
    // tableSparql writes no parameter placeholders, so nothing holds it.
    // SPARQL is offered wherever Cypher is (REQ-2252, amended 2026-11-29): a table the graph does
    // not serve gets neither.
    sparql:
      graph && labelOf(tb, graph) !== null && reader && vocabulary
        ? run("/sparql", "query", tableSparql(tb, reader, vocabulary), null)
        : null,
    graphql: reader ? run("/query", "query", tableGraphql(tb, reader)) : null,
    rest: reader ? run("/openapi", "openApiUrl", tableRest(tb, reader)) : null,
    grpc: reader ? tableGrpc(tb, reader) : null,
    jsonapi: reader ? run("/jsonapi", "jsonapiUrl", tableJsonApi(tb, reader)) : null,
    // An entity set is served only where it is read without arguments, so its read carries no
    // parameter placeholders and nothing holds it.
    odata: reader && odata ? run("/odata", "odataUrl", tableOData(tb, reader, odata), null) : null,
    // The SQL read's parameter placeholders hold its MCP request in the chat's draft too.
    mcp: sql === null ? null : sqlMcpLink(sql, mcpAsk, params),
  };
  return RELATIONSHIP_SURFACES.flatMap((surface) => {
    const link = built[surface];
    return link ? [{ surface, link }] : [];
  });
}

// REQ-2252 (amended 2026-11-22): a table whose aggregates are enabled has, on its API section, a
// link per surface that serves its aggregates to the acting role, each opening that surface's
// Explore editor with an aggregate query run at once: its count, and with group-by enabled its
// count per value of one of its columns. GraphQL, REST, JSON:API and gRPC serve them through the
// table's aggregate and group-by root fields, which the role's schema has only where the table
// enables them and the role may aggregate; Cypher, SQL and SPARQL count whatever they serve.

/** A table as its aggregate queries are built from it. */
export interface AggregateQueryTable extends RelationshipQueryTable {
  enableGroupBy: boolean;
  columns: { columnName: string; computedSqlAlias: string; isPrimaryKey: boolean }[];
}

type AggregateColumn = AggregateQueryTable["columns"][number];

/** The column a group-by groups on: the table's first that is not its key, else its first; none
 * when group-by is off. */
function groupColumn(tb: AggregateQueryTable): AggregateColumn | null {
  if (!tb.enableGroupBy || tb.columns.length === 0) return null;
  return tb.columns.find((c) => !c.isPrimaryKey) ?? tb.columns[0];
}

const norm = (name: string) => name.replace(/_/g, "").toLowerCase();

/** The table's ``variant`` root field as the role's schema spells it (``x_aggregate`` under
 * snake_case, ``xAggregate`` under camelCase: provisa/compiler/naming.py root_field_variant);
 * null when the role is not served it. */
function variantRoot(
  tb: RelationshipQueryTable,
  reader: MetaReader,
  variant: "aggregate" | "group_by",
): string | null {
  const root = rootOf(tb, reader);
  if (root === null) return null;
  const spellings =
    variant === "aggregate"
      ? [`${root}_aggregate`, `${root}Aggregate`]
      : [`${root}_group_by`, `${root}GroupBy`];
  return spellings.find((f) => reader.schema.rootType(f) !== null) ?? null;
}

/** The group column as the role's GraphQL schema spells it; null when it reads no such column. */
function gqlColumn(tb: AggregateQueryTable, reader: MetaReader, col: AggregateColumn) {
  const root = rootOf(tb, reader);
  const type = root ? reader.schema.rootType(root) : null;
  return type ? reader.schema.column(type, col.computedSqlAlias) : null;
}

export function tableAggregateGraphql(tb: AggregateQueryTable, reader: MetaReader): string | null {
  const col = groupColumn(tb);
  const gb = col ? variantRoot(tb, reader, "group_by") : null;
  const by = col && gb ? gqlColumn(tb, reader, col) : null;
  if (gb && by) return `{ ${gb}(by: [${by}]) { groupKey aggregate { count } } }`;
  const agg = variantRoot(tb, reader, "aggregate");
  return agg === null ? null : `{ ${agg} { aggregate { count } } }`;
}

export function tableAggregateSql(tb: AggregateQueryTable, reader: MetaReader): string | null {
  if (rootOf(tb, reader) === null) return null;
  const col = groupColumn(tb);
  if (col === null) return `select count(*) from ${tableSqlRef(tb)}`;
  const c = quoteIdent(col.computedSqlAlias);
  return `select ${c}, count(*) from ${tableSqlRef(tb)} group by ${c}`;
}

/** The node property the group column is read by; null when the label has no such property. */
function cypherProperty(
  tb: AggregateQueryTable,
  graph: GraphSchemaDoc,
  col: AggregateColumn,
): string | null {
  const node = graph.node_labels.find((n) => Number(n.table_id) === tb.id);
  return node?.properties.find((p) => norm(p) === norm(col.computedSqlAlias)) ?? null;
}

export function tableAggregateCypher(
  tb: AggregateQueryTable,
  graph: GraphSchemaDoc,
): string | null {
  const label = labelOf(tb, graph);
  if (label === null) return null;
  const col = groupColumn(tb);
  const prop = col ? cypherProperty(tb, graph, col) : null;
  return prop
    ? `MATCH (n:${label}) RETURN n.${prop} AS ${prop}, count(n) AS count`
    : `MATCH (n:${label}) RETURN count(n) AS count`;
}

export function tableAggregateSparql(
  tb: AggregateQueryTable,
  graph: GraphSchemaDoc,
  reader: MetaReader,
  vocabulary: SparqlVocabulary,
): string | null {
  const cls = tableClassOf(tb, reader, vocabulary);
  if (cls === null) return null;
  const namespaces = allPrefixes(vocabulary);
  const col = groupColumn(tb);
  const prop = col ? cypherProperty(tb, graph, col) : null;
  const pred = prop
    ? vocabulary.predicates.find(
        (p) => p.kind === "column" && p.label === cls.key && p.property === prop,
      )
    : undefined;
  const typed = `?s a ${compactIri(cls.iri, namespaces)} .`;
  const body = pred
    ? `SELECT ?v (COUNT(?s) AS ?count) WHERE {\n  ${typed} ?s ${compactIri(pred.iri, namespaces)} ?v .\n}\nGROUP BY ?v`
    : `SELECT (COUNT(?s) AS ?count) WHERE {\n  ${typed}\n}`;
  return withUsedPrefixes(body, namespaces);
}

/** The REST and JSON:API aggregate parameters: the count, grouped by the column's physical name
 * (the spelling ``groupBy`` takes) where the role is served the table's group-by. */
function aggregateParams(tb: AggregateQueryTable, reader: MetaReader): URLSearchParams | null {
  if (variantRoot(tb, reader, "aggregate") === null) return null;
  const params = new URLSearchParams({ aggregate: "count" });
  const col = groupColumn(tb);
  if (col && variantRoot(tb, reader, "group_by") !== null) params.set("groupBy", col.columnName);
  return params;
}

export function tableAggregateRest(tb: AggregateQueryTable, reader: MetaReader): string | null {
  const params = aggregateParams(tb, reader);
  return params === null
    ? null
    : `GET /data/rest/${tb.domainId}/${modelTableName(tb)}?${params.toString()}`;
}

export function tableAggregateJsonApi(tb: AggregateQueryTable, reader: MetaReader): string | null {
  const params = aggregateParams(tb, reader);
  return params === null
    ? null
    : `/data/jsonapi/${tb.domainId}/${modelTableName(tb)}?${params.toString()}`;
}

export function tableAggregateGrpc(tb: AggregateQueryTable, reader: MetaReader): QueryLink | null {
  const root = rootOf(tb, reader);
  if (root === null || variantRoot(tb, reader, "aggregate") === null) return null;
  const col = groupColumn(tb);
  const state =
    col && variantRoot(tb, reader, "group_by") !== null
      ? {
          grpcMethod: grpcMethod(root, "GroupBy"),
          grpcBody: { by: [col.columnName], funcs: ["count"] },
        }
      : { grpcMethod: grpcMethod(root, "Aggregate"), grpcBody: { funcs: ["count"] } };
  return { to: "/grpc", state: { ...state, autoRun: true } };
}

/** Each surface's aggregate query of ``tb`` as an Explore hand-off, run at once, in the order the
 * table's links show them; a surface that does not serve the role its aggregates is left out.
 * ``mcpAsk`` words the MCP chat's request. */
export function tableAggregateLinks(
  tb: AggregateQueryTable,
  surfaces: RelationshipSurfaces,
  mcpAsk: McpAsk,
): { surface: RelationshipSurface; link: QueryLink }[] {
  const { reader, graph, vocabulary } = surfaces;
  const run = (to: string, key: string, text: string | null): QueryLink | null =>
    text === null ? null : { to, state: explorerHandoff(to, { [key]: text }, null) };
  const sql = reader ? tableAggregateSql(tb, reader) : null;
  const built: Record<RelationshipSurface, QueryLink | null> = {
    cypher: graph ? run("/graph", "query", tableAggregateCypher(tb, graph)) : null,
    sql: run("/sql", "sql", sql),
    sparql:
      graph && reader && vocabulary
        ? run("/sparql", "query", tableAggregateSparql(tb, graph, reader, vocabulary))
        : null,
    graphql: reader ? run("/query", "query", tableAggregateGraphql(tb, reader)) : null,
    rest: reader ? run("/openapi", "openApiUrl", tableAggregateRest(tb, reader)) : null,
    grpc: reader ? tableAggregateGrpc(tb, reader) : null,
    jsonapi: reader ? run("/jsonapi", "jsonapiUrl", tableAggregateJsonApi(tb, reader)) : null,
    // The OData service serves no aggregate read ($apply is refused: provisa/api/odata/query.py
    // NOT_IMPLEMENTED), so no surface serves the role its aggregates over OData.
    odata: null,
    mcp: sql === null ? null : sqlMcpLink(sql, mcpAsk, null),
  };
  return RELATIONSHIP_SURFACES.flatMap((surface) => {
    const link = built[surface];
    return link ? [{ surface, link }] : [];
  });
}
