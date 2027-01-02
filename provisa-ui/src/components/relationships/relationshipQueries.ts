// Copyright (c) 2026 Kenneth Stott
// Canary: 5b8e2d41-7c93-4f6a-a1e0-3d9c7b52f816
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2252: a relationship's query on every surface that reads it, as an Explore hand-off: Cypher
// matches its type between its two node labels, SQL joins its two tables on its columns, SPARQL
// selects subject and object over its predicate, GraphQL reads its source with its field nested,
// REST reads its source with the field in ?fields=, gRPC calls its source's Query method with the
// relationship's own field in its read_mask (REQ-1929: REST and gRPC read a relationship nested),
// JSON:API reads its source with it included, and OData reads its source entity set with its navigation property expanded (amended 2026-11-29). Each by
// the names the acting role is served and with a row limit; a surface that does not serve the
// relationship to the role has no query. MCP asks the Explore MCP chat to run the SQL query with
// run_sql, wherever SQL is offered (REQ-1319, amended 2026-12-05: MCP on every Query it row).

import type { MetaReader } from "../../api/metaGraph";
import { rootKey } from "../../api/metaGraph";
import { modelTableName, quoteIdent, tableSqlRef } from "../../naming";
import { allPrefixes, compactIri, withUsedPrefixes, type SparqlVocabulary } from "../graph/sparql";
import { grpcExample } from "../../pages/data-products/tableExamples";
import type { McpAsk, ServedCommand } from "../commands/commandQueries";
import { keyColumns } from "./relationship-types";
import { explorerHandoff, type ExplorerHold } from "../../lib/explorerHandoff";
import { SERVICE_ROOT } from "../../api/odata";
import type { ODataEntitySet } from "../../pages/odata/metadata";
import { buildQueryUrl, EMPTY_QUERY } from "../../pages/odata/queryUrl";

/** The rows a relationship's query reads at most. */
export const RELATIONSHIP_QUERY_LIMIT = 25;

/** Where a query opens: the Explore page and the hand-off it reads. */
export interface QueryLink {
  to: string;
  state: Record<string, unknown>;
}

/** A registered table as its names are built: its id, domain, table name and alias. */
export interface RelationshipQueryTable {
  id: number;
  domainId: string;
  tableName: string;
  alias: string | null;
}

/** A table listed with its columns, each by the name SQL serves it by. */
export interface RelationshipQueryListed extends RelationshipQueryTable {
  columns: readonly { computedSqlAlias: string }[];
}

/** REQ-2281 (amended 2026-12-25): what the query of a source table's relationship to its entity
 * reads: the source row, how it matched, the golden record and the hub row, each table with its
 * columns; the hub or the golden record null where it is not listed. */
export interface RecordQuery {
  source: RelationshipQueryListed;
  hub: RelationshipQueryListed | null;
  golden: RelationshipQueryListed | null;
}

/** A relationship as its queries are built from it. Columns are stored key lists: comma-separated,
 * paired in order (provisa/compiler/sql_types.py key_list). */
export interface RelationshipQueryRef {
  source: RelationshipQueryTable;
  target: RelationshipQueryTable;
  sourceColumn: string;
  targetColumn: string;
  /** REQ-1586: the associative table a junction-backed edge goes through, and its columns pairing
   * with the source's and the target's; null on an FK/PK-backed edge. */
  via: {
    table: RelationshipQueryTable;
    /** The name the graph schema knows it by: its registered name, but a domain's entity link or
     * edge view by its kind's (entity_links), never its stored name (REQ-2281). */
    junctionName: string | null;
    sourceColumn: string;
    targetColumn: string;
    typeColumn: string | null;
    typeValue: string | null;
  } | null;
  /** The type it is served as in Cypher (stored by the server, never derived here). */
  cypherType: string | null;
  disableCypher: boolean;
  /** Its GraphQL field as stored (graphql_field), junction-backed edges included. */
  graphqlField: string | null;
  /** REQ-1417: its API name, which REST and JSON:API ?include= take; null when none. */
  physicalName: string | null;
  /** Set on a source table's generated relationship to an entity's hub or golden record. */
  record: RecordQuery | null;
}

/** The role's graph schema as /data/graph-schema serves it: the parts a query is named by. */
export interface GraphSchemaDoc {
  /** Each label's table, its key properties and every property it is read by. */
  node_labels: {
    label: string;
    table_id: number;
    pk_columns: string[];
    properties: string[];
    /** REQ-1986: the label's parameters, each by the property name a Cypher condition binds it
     * under (``n.<name>``, REQ-2518). */
    native_filter_columns: { name: string; type: string }[];
  }[];
  relationship_types: {
    type: string;
    source: string;
    target: string;
    /** The associative table a junction-backed edge traverses; null on an FK/PK-backed edge. */
    junction_table_name: string | null;
    /** What it joins (provisa/gql/label_map.py RelationshipMapping.join): its two ends sorted,
     * each JSON-encoded as [node key, column, source expression, source constant, junction
     * columns], then the junction table and its type. */
    join: string;
  }[];
  /** REQ-1159 (amended 2026-11-27): every command the role may use, by the names its call is
   * written with on each surface. */
  commands: ServedCommand[];
}

/** What the acting role is served, each read on its own; null while unread or refused. */
export interface RelationshipSurfaces {
  reader: MetaReader | null;
  graph: GraphSchemaDoc | null;
  vocabulary: SparqlVocabulary | null;
  /** REQ-2193: the entity sets of the role's OData $metadata. */
  odata: ODataEntitySet[] | null;
}

export const RELATIONSHIP_SURFACES = [
  "cypher",
  "sql",
  "sparql",
  "graphql",
  "rest",
  "grpc",
  "jsonapi",
  "odata",
  "mcp",
] as const;
export type RelationshipSurface = (typeof RELATIONSHIP_SURFACES)[number];
/** Every surface a Query it link opens: a relationship's, a table's, a command's and a metric's. */
export type QuerySurface = RelationshipSurface;

/** The Explore MCP chat's tool that runs a SQL read (api/mcp/chat.py _TOOLS). */
export const RUN_SQL_TOOL = "run_sql";

/** REQ-1319 (amended 2026-12-05): MCP's query of what a Query it row reads in SQL -- the Explore
 *  MCP chat asked, in the user's language (``mcpAsk``), to run that same SQL with run_sql. Sent at
 *  once, or, where the SQL is held (it carries parameter placeholders to fill in), left in the
 *  chat's draft for Send. */
export function sqlMcpLink(sql: string, mcpAsk: McpAsk, hold: ExplorerHold | null): QueryLink {
  const ask = mcpAsk(RUN_SQL_TOOL, JSON.stringify({ sql }));
  return { to: "/explore", state: hold === null ? { mcpQuestion: ask } : { mcpDraft: ask } };
}

const sqlText = (value: string): string => `'${value.replace(/'/g, "''")}'`;

/** ``a`` joined to ``b`` on their paired columns; null when the lists do not pair. */
function joinOn(a: string, aCols: string, b: string, bCols: string): string | null {
  const left = keyColumns(aCols);
  const right = keyColumns(bCols);
  if (left.length === 0 || left.length !== right.length) return null;
  return left.map((c, i) => `${a}.${quoteIdent(c)} = ${b}.${quoteIdent(right[i])}`).join(" and ");
}

/** SQL: the source joined to the target on the relationship's columns (through its junction). */
export function relationshipSql(rel: RelationshipQueryRef): string | null {
  const limit = `limit ${RELATIONSHIP_QUERY_LIMIT}`;
  if (rel.via === null) {
    const on = joinOn("s", rel.sourceColumn, "t", rel.targetColumn);
    if (on === null) return null;
    return `select * from ${tableSqlRef(rel.source)} as s join ${tableSqlRef(rel.target)} as t on ${on} ${limit}`;
  }
  const v = rel.via;
  const toVia = joinOn("s", rel.sourceColumn, "j", v.sourceColumn);
  const fromVia = joinOn("j", v.targetColumn, "t", rel.targetColumn);
  if (toVia === null || fromVia === null) return null;
  const typed =
    v.typeColumn && v.typeValue !== null
      ? ` and j.${quoteIdent(v.typeColumn)} = ${sqlText(v.typeValue)}`
      : "";
  return (
    `select * from ${tableSqlRef(rel.source)} as s` +
    ` join ${tableSqlRef(v.table)} as j on ${toVia}${typed}` +
    ` join ${tableSqlRef(rel.target)} as t on ${fromVia} ${limit}`
  );
}

/** How a source row matched, off its link, and the hub row's dates and state. */
const MATCH_COLUMNS = ["rung", "match", "score", "seen_at"];
const HUB_COLUMNS = ["first_seen", "last_seen", "retired"];

/** REQ-2281 (amended 2026-12-25): SQL of a source table's relationship to its entity, its columns
 * named: the source row's, how it matched, the golden values each as golden_COLUMN, and the hub
 * row's dates and state. The golden record and the hub are left joined, so a source row is shown
 * whatever is kept of it, and one the role is not served is left out with its columns. No two
 * result columns share a name: one a source column already has is named for its part too. */
export function recordSql(rel: RelationshipQueryRef, reader: MetaReader): string | null {
  const { record, via } = rel;
  if (record === null || via === null) return null;
  const toLink = joinOn("s", rel.sourceColumn, "j", via.sourceColumn);
  if (toLink === null) return null;
  const typeOf = (tb: RelationshipQueryTable) => {
    const root = reader.roots.get(rootKey(tb.domainId, tb.tableName));
    return root ? reader.schema.rootType(root) : null;
  };
  const served = (tb: RelationshipQueryListed | null): string[] => {
    const type = tb === null ? null : typeOf(tb);
    if (tb === null || type === null) return [];
    return tb.columns
      .map((c) => c.computedSqlAlias)
      .filter((c) => reader.schema.column(type, c) !== null);
  };
  const linkType = typeOf(via.table);
  if (linkType === null) return null;
  const taken = new Set<string>();
  const named = (table: string, column: string, as: string, part: string) => {
    let name = as;
    while (taken.has(name.toLowerCase())) name = `${part}_${name}`;
    taken.add(name.toLowerCase());
    const read = `${table}.${quoteIdent(column)}`;
    return name === column ? read : `${read} as ${quoteIdent(name)}`;
  };
  const hubColumns = served(record.hub);
  const goldenColumns = served(record.golden);
  const columns = [
    ...served(record.source).map((c) => named("s", c, c, "source")),
    ...MATCH_COLUMNS.filter((c) => reader.schema.column(linkType, c) !== null).map((c) =>
      named("j", c, c, "link"),
    ),
    ...goldenColumns
      .filter((c) => c !== rel.targetColumn)
      .map((c) => named("g", c, `golden_${c}`, "record")),
    ...HUB_COLUMNS.filter((c) => hubColumns.includes(c)).map((c) => named("h", c, c, "hub")),
  ];
  if (columns.length === 0) return null;
  const typed =
    via.typeColumn && via.typeValue !== null
      ? ` and j.${quoteIdent(via.typeColumn)} = ${sqlText(via.typeValue)}`
      : "";
  const onKey = (t: string) => joinOn("j", via.targetColumn, t, rel.targetColumn);
  const left = (tb: RelationshipQueryListed | null, columnsRead: string[], t: string) =>
    tb === null || columnsRead.length === 0
      ? ""
      : ` left join ${tableSqlRef(tb)} as ${t} on ${onKey(t)}`;
  return (
    `select ${columns.join(", ")} from ${tableSqlRef(record.source)} as s` +
    ` join ${tableSqlRef(via.table)} as j on ${toLink}${typed}` +
    left(record.golden, goldenColumns, "g") +
    left(record.hub, hubColumns, "h") +
    ` limit ${RELATIONSHIP_QUERY_LIMIT}`
  );
}

const labelOf = (graph: GraphSchemaDoc, tableId: number): string | null =>
  graph.node_labels.find((n) => Number(n.table_id) === tableId)?.label ?? null;

/** The columns each end of an FK/PK-backed edge joins on, as its graph-schema join names them. */
function joinedColumns(join: string): [string[], string[]] | null {
  const [ends] = JSON.parse(join) as [string[], unknown, unknown];
  if (ends.length !== 2) return null;
  const [a, b] = ends.map((end) => JSON.parse(end) as [string, string | null, ...unknown[]]);
  if (a[1] === null || b[1] === null) return null;
  return [keyColumns(a[1]), keyColumns(b[1])];
}

const sameKeys = (a: string[], b: string[]) =>
  a.length === b.length && a.every((k, i) => k === b[i]);

/** Whether a served edge is this relationship: a junction-backed one by its junction table and
 * nominated type, an FK/PK-backed one by the columns it joins. The schema build names an
 * unaliased FK/PK edge by its GraphQL field, not by the type the admin list stores, so the
 * columns, not the stored type, tell which served edge it is. */
function isEdgeOf(
  rel: RelationshipQueryRef,
  edge: GraphSchemaDoc["relationship_types"][number],
): boolean {
  if (rel.via !== null) {
    return edge.junction_table_name === rel.via.junctionName && edge.type === rel.cypherType;
  }
  if (edge.junction_table_name !== null) return false;
  const joined = joinedColumns(edge.join);
  if (joined === null) return false;
  const [source, target] = [keyColumns(rel.sourceColumn), keyColumns(rel.targetColumn)];
  return (
    (sameKeys(joined[0], source) && sameKeys(joined[1], target)) ||
    (sameKeys(joined[0], target) && sameKeys(joined[1], source))
  );
}

/** The two node labels and the type the role is served the relationship as; null when its graph
 * schema has no such edge (excluded from Cypher, or an end it cannot read). Of two served edges
 * with one join (one edge declared twice), the one under the stored type. */
function servedEdge(
  rel: RelationshipQueryRef,
  graph: GraphSchemaDoc,
): { source: string; target: string; type: string; join: string } | null {
  if (rel.disableCypher) return null;
  const source = labelOf(graph, rel.source.id);
  const target = labelOf(graph, rel.target.id);
  if (source === null || target === null) return null;
  const served = graph.relationship_types.filter(
    (r) => r.source === source && r.target === target && isEdgeOf(rel, r),
  );
  const edge = served.find((r) => r.type === rel.cypherType) ?? served[0];
  return edge ? { source, target, type: edge.type, join: edge.join } : null;
}

/** Cypher: the relationship's type between its two node labels. */
export function relationshipCypher(
  rel: RelationshipQueryRef,
  graph: GraphSchemaDoc,
): string | null {
  const edge = servedEdge(rel, graph);
  if (edge === null) return null;
  return `MATCH (a:${edge.source})-[r:${edge.type}]->(b:${edge.target}) RETURN a, r, b LIMIT ${RELATIONSHIP_QUERY_LIMIT}`;
}

/** SPARQL: subject and object over the relationship's predicate, each typed by its end's class.
 * The vocabulary names an edge's ends, and the labels its classes type, by the label map's node
 * keys (provisa/sparql_query/vocabulary.py build_vocabulary), where the graph schema names them by
 * their Cypher labels; both serve the edge's type and its join, which find the served edge's
 * predicate and, through its ends, their classes. */
export function relationshipSparql(
  rel: RelationshipQueryRef,
  graph: GraphSchemaDoc,
  vocabulary: SparqlVocabulary,
): string | null {
  const edge = servedEdge(rel, graph);
  if (edge === null) return null;
  const predicate = vocabulary.edges.find((e) => e.type === edge.type && e.join === edge.join);
  if (!predicate) return null;
  const classOf = (key: string) =>
    vocabulary.classes.find((c) => c.kind === "table" && c.labels.includes(key))?.iri;
  const domain = classOf(predicate.source);
  const range = classOf(predicate.target);
  if (!domain || !range) return null;
  const namespaces = allPrefixes(vocabulary);
  const [d, p, r] = [domain, predicate.iri, range].map((iri) => compactIri(iri, namespaces));
  const body = `SELECT * WHERE {\n  ?s a ${d} . ?s ${p} ?o . ?o a ${r} .\n}\nLIMIT ${RELATIONSHIP_QUERY_LIMIT}`;
  return withUsedPrefixes(body, namespaces);
}

/** The source's root field and type, and the relationship's field on it with the type it reaches,
 * as the role's GraphQL schema names them; null when the role is not served one of them. */
function graphqlPath(rel: RelationshipQueryRef, reader: MetaReader) {
  if (!rel.graphqlField) return null;
  const root = reader.roots.get(rootKey(rel.source.domainId, rel.source.tableName));
  const type = root ? reader.schema.rootType(root) : null;
  if (!root || !type) return null;
  const field = reader.schema.relationship(type, rel.graphqlField);
  if (!field) return null;
  return { root, type, field };
}

/** GraphQL: the source's columns with the relationship's field nested, its target's columns in it. */
export function relationshipGraphql(rel: RelationshipQueryRef, reader: MetaReader): string | null {
  const path = graphqlPath(rel, reader);
  if (path === null) return null;
  const own = reader.schema.scalars(path.type);
  const related = reader.schema.scalars(path.field.type);
  if (related.length === 0) return null;
  return `{ ${path.root}(limit: ${RELATIONSHIP_QUERY_LIMIT}) { ${[...own, `${path.field.name} { ${related.join(" ")} }`].join(" ")} } }`;
}

/** REST: the source's columns with the relationship's field in ?fields=, which reads the related
 * row's columns (provisa/api/rest/generator.py: a segment naming a relationship whole). */
export function relationshipRest(rel: RelationshipQueryRef, reader: MetaReader): string | null {
  const path = graphqlPath(rel, reader);
  if (path === null) return null;
  if (reader.schema.scalars(path.field.type).length === 0) return null;
  const fields = [...reader.schema.scalars(path.type), path.field.name].join(",");
  return `GET /data/rest/${rel.source.domainId}/${modelTableName(rel.source)}?fields=${fields}&limit=${RELATIONSHIP_QUERY_LIMIT}`;
}

/** A relationship's field of its source's gRPC {Type} message: its GraphQL relationship field in
 * proto3 snake_case, ``__`` taken to ``_`` (``buildingPermit`` is ``building_permit``). Mirrors
 * provisa/grpc/proto_gen.py proto_relation_field_name over provisa/compiler/naming.py
 * _to_snake_case; tests/fixtures/proto_relation_field_names.json pins both to one set of examples. */
export function protoRelationFieldName(graphqlField: string): string {
  return graphqlField
    .replace(/([A-Z]+)([A-Z][a-z])/g, "$1_$2")
    .replace(/([a-z0-9])([A-Z])/g, "$1_$2")
    .toLowerCase()
    .replace(/__/g, "_");
}

/** gRPC: the source's Query method, its read_mask naming the relationship's source columns and,
 * through the relationship's own field (REQ-1929: one per relationship, named by its GraphQL
 * relationship field), the related table's join columns. A source column taking the field's name
 * is a collision proto_gen refuses, so the relationship has no gRPC field and no query. */
export function relationshipGrpc(
  rel: RelationshipQueryRef,
  reader: MetaReader,
): { method: string; body: Record<string, unknown> } | null {
  const path = graphqlPath(rel, reader);
  if (path === null) return null;
  const call = grpcExample(reader, rel.source);
  if (call === null) return null;
  const relation = protoRelationFieldName(path.field.name);
  const taken = reader.schema
    .scalars(path.type)
    .some((c) => protoRelationFieldName(c) === relation);
  if (taken) return null;
  const columns = keyColumns(rel.sourceColumn);
  const related = keyColumns(rel.targetColumn);
  if (columns.some((c) => reader.schema.column(path.type, c) === null)) return null;
  if (related.some((c) => reader.schema.column(path.field.type, c) === null)) return null;
  const protoName = (name: string) => name.replace(/__/g, "_");
  return {
    method: call.state.grpcMethod as string,
    body: {
      read_mask: {
        paths: [...columns.map(protoName), ...related.map((c) => `${relation}.${protoName(c)}`)],
      },
      limit: RELATIONSHIP_QUERY_LIMIT,
    },
  };
}

/** JSON:API: the source's resources with the relationship included. JSON:API serves a relationship
 * GraphQL serves, by its SQL-plane name, to a target whose resources have an id (a key, or an id
 * column). */
export function relationshipJsonApi(
  rel: RelationshipQueryRef,
  reader: MetaReader,
  graph: GraphSchemaDoc | null,
): string | null {
  if (!rel.physicalName) return null;
  const path = graphqlPath(rel, reader);
  if (path === null) return null;
  const keyed =
    (graph?.node_labels.find((n) => Number(n.table_id) === rel.target.id)?.pk_columns.length ?? 0) >
      0 || reader.schema.scalars(path.field.type).includes("id");
  if (!keyed) return null;
  const query = new URLSearchParams({
    include: rel.physicalName,
    "page[size]": String(RELATIONSHIP_QUERY_LIMIT),
  });
  return `/data/jsonapi/${rel.source.domainId}/${modelTableName(rel.source)}?${query.toString()}`;
}

/** OData: the source's entity set with the relationship's navigation property expanded, by the
 * names the role's $metadata serves (provisa/api/odata/model.py: an entity set is named by its
 * table's root field, a navigation property by its relationship's GraphQL field); null when the
 * role is not served that set or that property. */
export function relationshipOData(
  rel: RelationshipQueryRef,
  reader: MetaReader,
  odata: ODataEntitySet[],
): string | null {
  const path = graphqlPath(rel, reader);
  if (path === null) return null;
  const set = odata.find((s) => s.name === path.root);
  const navigation = set?.navigations.find((n) => n.name === path.field.name);
  if (!set || !navigation) return null;
  return buildQueryUrl(SERVICE_ROOT, set.name, {
    ...EMPTY_QUERY,
    expand: [navigation.name],
    top: RELATIONSHIP_QUERY_LIMIT,
  });
}

/** Whether the role reads every table the relationship's SQL names: each has a root field in its
 * schema (/data/graph-schema lists every table the role reads, junctions included). */
function readsTables(rel: RelationshipQueryRef, reader: MetaReader): boolean {
  const tables = [rel.source, rel.target, ...(rel.via ? [rel.via.table] : [])];
  return tables.every((tb) => reader.roots.has(rootKey(tb.domainId, tb.tableName)));
}

const grpcLink = (
  call: { method: string; body: Record<string, unknown> } | null,
): QueryLink | null =>
  call === null
    ? null
    : { to: "/grpc", state: { grpcMethod: call.method, grpcBody: call.body, autoRun: true } };

/** Each surface's query of ``rel`` as an Explore hand-off, run at once, in the order shown; a
 * surface the role is not served the relationship on is left out. ``mcpAsk`` words the MCP
 * chat's request. */
export function relationshipQueryLinks(
  rel: RelationshipQueryRef,
  surfaces: RelationshipSurfaces,
  mcpAsk: McpAsk,
): { surface: RelationshipSurface; link: QueryLink }[] {
  const { reader, graph, vocabulary, odata } = surfaces;
  const run = (to: string, key: string, text: string | null): QueryLink | null =>
    text === null ? null : { to, state: explorerHandoff(to, { [key]: text }, null) };
  const sql =
    reader && readsTables(rel, reader)
      ? rel.record === null
        ? relationshipSql(rel)
        : recordSql(rel, reader)
      : null;
  const built: Record<RelationshipSurface, QueryLink | null> = {
    cypher: graph ? run("/graph", "query", relationshipCypher(rel, graph)) : null,
    sql: run("/sql", "sql", sql),
    sparql:
      graph && vocabulary
        ? run("/sparql", "query", relationshipSparql(rel, graph, vocabulary))
        : null,
    graphql: reader ? run("/query", "query", relationshipGraphql(rel, reader)) : null,
    rest: reader ? run("/openapi", "openApiUrl", relationshipRest(rel, reader)) : null,
    grpc: reader ? grpcLink(relationshipGrpc(rel, reader)) : null,
    jsonapi: reader ? run("/jsonapi", "jsonapiUrl", relationshipJsonApi(rel, reader, graph)) : null,
    odata:
      reader && odata ? run("/odata", "odataUrl", relationshipOData(rel, reader, odata)) : null,
    mcp: sql === null ? null : sqlMcpLink(sql, mcpAsk, null),
  };
  return RELATIONSHIP_SURFACES.flatMap((surface) => {
    const link = built[surface];
    return link ? [{ surface, link }] : [];
  });
}

/** The suffix of an entity's golden record's name (provisa/entities/served.py GOLDEN_SUFFIX). */
const GOLDEN_SUFFIX = "__golden";
const ENTITIES_DOMAIN = "entities";

/** What the query of the relationship ``id`` reads of its entity, where it is one a source table's
 * grounding generates: to the hub, or to a view of the entity's golden records (the served one, or
 * one a domain adopted). Told by its id, written for its entity, its target and its source table's
 * domain, name and id (provisa/entities/relationships.py table_part and relationship_id, served.py
 * golden_relationship_id). */
function recordQuery(
  id: string,
  source: RelationshipQueryListed,
  target: RelationshipQueryListed,
  tables: readonly RelationshipQueryListed[],
): RecordQuery | null {
  const entities = tables.filter((tb) => tb.domainId === ENTITIES_DOMAIN && tb.alias !== null);
  const from = `${source.domainId}:${source.tableName}:${source.id}`;
  if (entities.includes(target) && id === `entity:${target.alias}:${from}`) {
    const golden = entities.find((tb) => tb.alias === `${target.alias}${GOLDEN_SUFFIX}`);
    return { source, hub: target, golden: golden ?? null };
  }
  if (!id.startsWith("entity-golden:")) return null;
  const hub = entities.find(
    (tb) => id === `entity-golden:${tb.alias}:${target.tableName}:${from}`,
  );
  // A hub the caller is not listed leaves its columns out; the golden record is still read.
  return { source, hub: hub ?? null, golden: target };
}

/** An admin-listed relationship as its queries are built, its tables found in ``tables`` by id;
 * null for one that reaches a function, or whose tables are not listed. */
export function relationshipQueryRef(
  r: {
    id: number | string;
    sourceTableId: number;
    targetTableId: number | null;
    sourceColumn: string;
    targetColumn: string | null;
    viaTableId: number | null;
    viaTableName: string | null;
    viaSourceColumn: string | null;
    viaTargetColumn: string | null;
    viaTypeColumn: string | null;
    viaTypeValue: string | null;
    cypherType: string | null;
    disableCypher: boolean;
    graphqlAlias: string | null;
    physicalName: string | null;
  },
  tables: readonly RelationshipQueryListed[],
): RelationshipQueryRef | null {
  const byId = (id: number | null) => (id === null ? undefined : tables.find((tb) => tb.id === id));
  const pick = (tb: RelationshipQueryTable): RelationshipQueryTable => ({
    id: tb.id,
    domainId: tb.domainId,
    tableName: tb.tableName,
    alias: tb.alias,
  });
  const source = byId(r.sourceTableId);
  const target = byId(r.targetTableId);
  if (!source || !target || r.targetColumn === null) return null;
  let via: RelationshipQueryRef["via"] = null;
  if (r.viaTableId !== null) {
    const table = byId(r.viaTableId);
    if (!table || r.viaSourceColumn === null || r.viaTargetColumn === null) return null;
    via = {
      table: pick(table),
      junctionName: r.viaTableName,
      sourceColumn: r.viaSourceColumn,
      targetColumn: r.viaTargetColumn,
      typeColumn: r.viaTypeColumn,
      typeValue: r.viaTypeValue,
    };
  }
  return {
    source: pick(source),
    target: pick(target),
    sourceColumn: r.sourceColumn,
    targetColumn: r.targetColumn,
    via,
    cypherType: r.cypherType,
    disableCypher: r.disableCypher,
    // The admin list's graphqlAlias is the pinned alias or the stored GraphQL field
    // (provisa/api/admin/db_queries.py); a junction-backed edge stores its nominated-label
    // field the same way (provisa/compiler/naming.py junction_field_name).
    graphqlField: r.graphqlAlias,
    physicalName: r.physicalName,
    record: via === null ? null : recordQuery(String(r.id), source, target, tables),
  };
}
