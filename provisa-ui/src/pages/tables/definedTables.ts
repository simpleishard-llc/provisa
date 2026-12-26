// Copyright (c) 2026 Kenneth Stott
// Canary: 1c9d6e42-8a07-4b3f-b5d2-60f7e1a9c384
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2234: a table defined in Register tables rather than picked from the source's list: what it
// reads (a topic, a collection, the keys of a pattern) and its columns, read from the source or
// written by hand. A Redis, Elasticsearch or Prometheus one is saved to its source's mapping,
// where the source's reader finds it; the others are the table their source names.

import type { DefinedTableInput, discoverSourceSchema } from "../../api/admin";
import { MAPPING_TYPES } from "../sources/constants";
import type { ColumnForm } from "./types";

/** What a defined table reads, every type's fields; a type shows and sends its own. */
export interface TableDefinition {
  collection: string;
  keyspace: string;
  table: string;
  topic: string;
  registryUrl: string;
  bootstrapServers: string;
  keyPattern: string;
  keyColumn: string;
  valueType: string;
  indexPattern: string;
  metric: string;
  valueColumn: string;
  defaultRange: string;
}

export const NEW_DEFINITION: TableDefinition = {
  collection: "",
  keyspace: "",
  table: "",
  topic: "",
  registryUrl: "",
  bootstrapServers: "",
  keyPattern: "",
  keyColumn: "",
  valueType: "hash",
  indexPattern: "",
  metric: "",
  valueColumn: "value",
  defaultRange: "1h",
};

export type DefinitionField = keyof TableDefinition;

/** The fields a type's table cannot be registered without. A Kafka table is named after its
 * source, and its topic is needed only to read the columns. */
const REQUIRED: Record<string, DefinitionField[]> = {
  mongodb: ["collection"],
  cassandra: ["keyspace", "table"],
  redis: ["keyPattern", "keyColumn"],
  elasticsearch: ["indexPattern"],
  prometheus: ["metric", "valueColumn", "defaultRange"],
  kafka: [],
};

export function requiredDefinition(
  sourceType: string,
  definition: TableDefinition,
): Partial<Record<DefinitionField, string>> {
  return Object.fromEntries(REQUIRED[sourceType].map((field) => [field, definition[field]]));
}

/** The types a column of which is read from a place of its own: a document's path, a hash's field. */
export const READS_PATHS = new Set(["mongodb", "elasticsearch", "redis"]);

/** A defined table's columns as they are registered. A Redis column's hash field is in the
 * source's mapping, which its reader reads; the table's own column has no path. */
export function registeredAs(sourceType: string, columns: ColumnForm[]): ColumnForm[] {
  return sourceType === "redis" ? columns.map((c) => ({ ...c, path: null })) : columns;
}

/** A table whose name the person gives, being an entry of its source's mapping. */
export const namesItsTable = (sourceType: string) => MAPPING_TYPES.has(sourceType);

/** The name a defined table is registered under: `given` where the person names it, else what
 * its source calls it. A Kafka source has one table, named after the source. */
export function definedTableName(
  sourceType: string,
  definition: TableDefinition,
  sourceId: string,
  given: string,
): string {
  if (namesItsTable(sourceType)) return given;
  if (sourceType === "mongodb") return definition.collection.trim();
  if (sourceType === "cassandra") return definition.table.trim();
  return sourceId;
}

/** The schema a defined table is under: the source's database, a keyspace, or the one schema. */
export function definedSchemaName(
  sourceType: string,
  definition: TableDefinition,
  database: string,
): string {
  if (sourceType === "mongodb") return database;
  if (sourceType === "cassandra") return definition.keyspace.trim();
  return "default";
}

/** What the source is asked to read the columns of. */
export function discoveryHints(
  sourceType: string,
  definition: TableDefinition,
): NonNullable<Parameters<typeof discoverSourceSchema>[1]> {
  switch (sourceType) {
    case "mongodb":
      return { collection: definition.collection.trim() };
    case "elasticsearch":
      return { index: definition.indexPattern.trim() };
    case "cassandra":
      return { keyspace: definition.keyspace.trim(), table: definition.table.trim() };
    case "prometheus":
      return { metric: definition.metric.trim() };
    default:
      return {
        topic: definition.topic.trim(),
        schema_registry_url: definition.registryUrl.trim() || undefined,
        bootstrap_servers: definition.bootstrapServers.trim() || undefined,
      };
  }
}

/** The columns every row of the table has beside those defined: a Redis key, a sample's time and
 * value. */
export function rowColumns(
  sourceType: string,
  definition: TableDefinition,
): { name: string; dataType: string }[] {
  if (sourceType === "redis") {
    const key = { name: definition.keyColumn.trim(), dataType: "text" };
    return definition.valueType === "string" ? [key, { name: "value", dataType: "text" }] : [key];
  }
  if (sourceType === "prometheus") {
    return [
      { name: "timestamp", dataType: "timestamp" },
      { name: definition.valueColumn.trim(), dataType: "double" },
    ];
  }
  return [];
}

/** The table as its source's mapping is given it. */
export function definedTableInput(
  sourceType: string,
  definition: TableDefinition,
  name: string,
  columns: ColumnForm[],
): DefinedTableInput {
  const own = {
    redis: {
      key_pattern: definition.keyPattern.trim(),
      key_column: definition.keyColumn.trim(),
      value_type: definition.valueType,
    },
    elasticsearch: { index: definition.indexPattern.trim() },
    prometheus: {
      metric: definition.metric.trim(),
      value_column: definition.valueColumn.trim(),
      default_range: definition.defaultRange.trim(),
    },
  }[sourceType];
  return {
    name: name.trim(),
    columns: columns.map((c) => ({
      name: c.name,
      data_type: c.dataType,
      path: c.path?.trim() || undefined,
    })),
    ...own,
  };
}
