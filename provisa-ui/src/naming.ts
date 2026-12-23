// Copyright (c) 2026 Kenneth Stott
// Canary: bc4d562d-6c76-4105-ba11-da583219d683
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

/**
 * TypeScript mirror of provisa/gql/label_map.py naming utilities.
 *
 * These functions derive Cypher labels from raw DB table names using the same
 * rules as the Python backend so that the UI and backend agree on label format.
 */

/** Mirror of Python _pascal(): uppercase first letter of each word segment. */
export function toPascal(s: string): string {
  const parts = s.split(/[_-]+/).filter(Boolean);
  if (parts.length === 1) return s.length > 0 ? s[0].toUpperCase() + s.slice(1) : s;
  return parts.map((p) => p.charAt(0).toUpperCase() + p.slice(1)).join("");
}

/**
 * Mirror of Python _split_cypher_labels():
 * "shelter__animalBreeds" → ["Shelter", "AnimalBreeds"]
 * "orders"               → [null,      "Orders"]
 */
export function splitCypherLabels(fieldName: string): [string | null, string] {
  const idx = fieldName.indexOf("__");
  if (idx >= 0) {
    return [toPascal(fieldName.slice(0, idx)), toPascal(fieldName.slice(idx + 2))];
  }
  return [null, toPascal(fieldName)];
}

/**
 * Extract the table-label part from a raw DB table name.
 * "shelter__animalBreeds" → "AnimalBreeds"
 * "pets"                 → "Pets"
 */
export function tableLabel(dbTableName: string): string {
  return splitCypherLabels(dbTableName)[1];
}

/** Mirror of Python domain_to_sql_name (REQ-471): domain id → the SQL schema name it's exposed as. */
export function domainToSqlName(domainId: string): string {
  return domainId.replace(/[^a-zA-Z0-9]/g, "_").replace(/^_+|_+$/g, "");
}

/** Mirror of Python _to_snake_case: camelCase/PascalCase → snake_case. */
export function toSnakeCase(name: string): string {
  let s = name.replace(/([A-Z]+)([A-Z][a-z])/g, "$1_$2");
  s = s.replace(/([a-z0-9])([A-Z])/g, "$1_$2");
  return s.toLowerCase();
}

/**
 * Mirror of Python _to_pascal_case: snake_case or kebab-case → PascalCase. A word that starts with
 * a digit keeps the underscore before it (case cannot mark that boundary); a word with an internal
 * capital keeps its casing and only gains a capital first letter; any other word is capitalized.
 */
export function toPascalCase(name: string): string {
  const result: string[] = [];
  for (const part of name.split(/[_-]+/)) {
    const chars = Array.from(part); // code points, as Python indexes a str
    if (chars.length === 0) continue;
    if (result.length > 0 && /^\p{Nd}$/u.test(chars[0])) result.push("_");
    const head = chars[0].toUpperCase();
    const tail = chars.slice(1).join("");
    const hasInternalUpper = chars.slice(1).some((c) => /^\p{Uppercase}$/u.test(c));
    result.push(head + (hasInternalUpper ? tail : tail.toLowerCase()));
  }
  return result.join("");
}

/** Mirror of Python _to_camel_case: PascalCase with its first letter lowered. */
export function toCamelCase(name: string): string {
  const pascal = toPascalCase(name);
  const chars = Array.from(pascal);
  if (chars.length === 0) return pascal;
  return chars[0].toLowerCase() + chars.slice(1).join("");
}

/** Mirror of Python PRESET_CONVENTIONS (REQ-416): the conventions the server stores. */
export const PRESET_CONVENTIONS = [
  "snake",
  "hasura_graphql",
  "hasura_graphql_default",
  "apollo_graphql",
  "postgraphile_graphql",
] as const;

export type NamingPreset = (typeof PRESET_CONVENTIONS)[number];

/** Mirror of Python _CONVENTION_ALIASES: the Hasura/DDN literals and the preset each names. */
const CONVENTION_ALIASES: Readonly<Record<string, NamingPreset>> = {
  "hasura-default": "hasura_graphql",
  "graphql-default": "hasura_graphql_default",
  graphql: "apollo_graphql",
  postgraphile: "postgraphile_graphql",
};

/** Mirror of Python VALID_CONVENTIONS: the presets plus the literals that resolve to them. */
export const VALID_CONVENTIONS: ReadonlySet<string> = new Set([
  ...PRESET_CONVENTIONS,
  ...Object.keys(CONVENTION_ALIASES),
]);

/** Mirror of Python normalize_convention: a Hasura/DDN literal → its preset; else unchanged. */
export function normalizeConvention(convention: string): string {
  return Object.hasOwn(CONVENTION_ALIASES, convention)
    ? CONVENTION_ALIASES[convention]
    : convention;
}

function unknownConvention(convention: string): Error {
  return new Error(
    `unknown naming convention ${JSON.stringify(convention)}; expected one of ` +
      JSON.stringify([...VALID_CONVENTIONS].sort()),
  );
}

/** Mirror of Python preset_convention: the preset a named convention is; throws for any other name. */
export function presetConvention(convention: string): NamingPreset {
  const preset = normalizeConvention(convention);
  if (!(PRESET_CONVENTIONS as readonly string[]).includes(preset)) {
    throw unknownConvention(convention);
  }
  return preset as NamingPreset;
}

/**
 * Mirror of Python apply_convention: apply a naming convention preset (or a Hasura/DDN literal for
 * one) to a name. snake and hasura_graphql name in snake_case, apollo_graphql,
 * hasura_graphql_default and postgraphile_graphql in camelCase. Any other name throws: naming.py refuses it, and reading it
 * as snake renamed in silence.
 */
export function applyConvention(name: string, convention: string): string {
  const preset = presetConvention(convention);
  if (preset === "snake" || preset === "hasura_graphql") return toSnakeCase(name);
  return toCamelCase(name);
}

/**
 * REQ-1586: split a stored key declaration into its ordered columns. Mirror of Python key_list
 * (provisa/compiler/sql_types.py). A junction end and the relationship end it pairs with are each
 * a comma-separated ordered list, so a composite key is mapped by listing its columns in order.
 */
export function keyList(stored: string | null | undefined): string[] {
  if (!stored) return [];
  return stored
    .split(",")
    .map((p) => p.trim())
    .filter((p) => p.length > 0);
}

/** The parts of a registered table that its SQL name is built from. */
export interface SqlNamedTable {
  domainId: string;
  tableName: string;
  alias?: string | null;
}

/**
 * REQ-256, REQ-2281: the name REST and JSON:API address a registered table by
 * (`/<domain>/<name>`) and JSON:API types its resources with: its alias, its model name, where it
 * has one, else its table name (the server's naming.model_table_name). An entity view's stored
 * name is its registration's alone and never appears in a request.
 */
export function modelTableName(table: Pick<SqlNamedTable, "tableName" | "alias">): string {
  return table.alias || table.tableName;
}

/** A registered column, as the names SQL serves it by are built from: its alias, else its name. */
export interface SqlNamedColumn {
  columnName: string;
  alias?: string | null;
}

/** The name SQL serves a registered column by: its alias where one is set, else its name. */
export function modelColumnName(column: SqlNamedColumn): string {
  return column.alias || column.columnName;
}

/**
 * A registered table as a reader is shown it by the name SQL serves: its domain, then its alias
 * where one is set, else its table name. For display alone: what finds a table goes by its id or
 * its registered name (catalogTableName, relationName).
 */
export function modelTableLabel(table: SqlNamedTable): string {
  return catalogTableName({ domainId: table.domainId, tableName: modelTableName(table) });
}

/** A column as a reader is shown it beside its table: ``table.column``, each by the name SQL
 * serves it by. */
export function modelColumnLabel(
  table: Pick<SqlNamedTable, "tableName" | "alias">,
  column: SqlNamedColumn,
): string {
  return `${modelTableName(table)}.${modelColumnName(column)}`;
}

/**
 * REQ-471: the quoted, domain-qualified name a statement uses for a registered table -- the
 * domain's SQL name, then the table's alias where it has one. This is the ONE place that name is
 * built: the governed pipeline resolves it (stage2's table map) and it does not resolve a table
 * named by its physical schema. No caller writes the name out by hand
 * (src/__tests__/oneTableSqlName.test.ts).
 */
export function tableSqlRef(table: SqlNamedTable): string {
  return `${quoteIdent(domainToSqlName(table.domainId))}.${quoteIdent(table.alias || table.tableName)}`;
}

/** A registered table's served SQL names, as the server's names table gives them (REQ-2361). */
export interface ServedSqlTable {
  sqlSchema: string | null;
  sqlName: string | null;
}

/**
 * REQ-2361: the quoted, schema-qualified name a statement uses for a saved table, read from the
 * server's names table (the table's `sqlSchema` and `sqlName`) and never computed here. Null when
 * the published build names no such table: it is not served, so nothing names it.
 */
export function servedSqlRef(table: ServedSqlTable): string | null {
  if (!table.sqlSchema || !table.sqlName) return null;
  return `${quoteIdent(table.sqlSchema)}.${quoteIdent(table.sqlName)}`;
}

/** A column of a registered table as a statement names it: the table's SQL name, then the column. */
export function columnSqlRef(table: SqlNamedTable, columnName: string): string {
  return `${quoteIdent(table.alias || table.tableName)}.${quoteIdent(columnName)}`;
}

/**
 * THE one way the UI writes an identifier into a statement: double-quoted, with a double quote
 * inside the name doubled. A name is written into a statement nowhere else — a column called
 * `a"b` is one identifier, never the end of one and the start of something else.
 */
export function quoteIdent(name: string): string {
  return `"${name.replace(/"/g, '""')}"`;
}

/** The unquoted `domain.table_name` relation name the server reports a registered table under. */
export function relationName(table: { domainId: string; tableName: string }): string {
  return `${domainToSqlName(table.domainId)}.${table.tableName}`;
}

/** A registered table as the catalog names it to a reader: its domain, then its table name. */
export function catalogTableName(table: { domainId: string; tableName: string }): string {
  return `${table.domainId}.${table.tableName}`;
}

/**
 * A lineage relation as a reader is shown it. A registered table is named as the catalog names it.
 * Lineage also holds relations that are no registered table — what a view's SQL reads that the
 * registry does not describe (REQ-1626: the graph is the whole model) and what a statement command
 * writes (REQ-2001) — and such a relation's name is its identity, so it is shown by that name.
 * ``catalog`` maps each registered table's relation name to its catalog name.
 */
export function lineageRelationLabel(
  relation: string,
  catalog: ReadonlyMap<string, string>,
): string {
  const registered = catalog.get(relation);
  if (registered !== undefined) return registered;
  return relation;
}

/** Mirror of Python source_to_catalog (REQ-471): a source id as the engine catalog name. */
export function sourceToCatalog(sourceId: string): string {
  return sourceId.replace(/-/g, "_");
}

/**
 * The `catalog.schema.table` name of a registered table's physical relation. The server reads the
 * schema and table parts as they are stored (compiler/actions_schema.py looks a returned table up
 * by its stored schema and table name), so neither is rewritten here.
 */
export function physicalRelationName(table: {
  sourceId: string;
  schemaName: string;
  tableName: string;
}): string {
  return `${sourceToCatalog(table.sourceId)}.${table.schemaName}.${table.tableName}`;
}
