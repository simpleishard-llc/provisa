// Copyright (c) 2026 Kenneth Stott
// Canary: f3cd6959-acca-4026-95ce-3c6a45008d24
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import type { TFunction } from "i18next";
import { domainToSqlName } from "../../naming";
import type {
  RegisteredTable,
  RelationKind,
  Relationship,
  RelationshipParameter,
  RelationshipShape,
} from "../../types/admin";

/** The name a relationship gives a table, and the one its save resolves: the table's alias when
 *  it has one, its table name otherwise (the virtual name, REQ-014). */
export function tableRef(table: Pick<RegisteredTable, "alias" | "tableName">): string {
  return table.alias ?? table.tableName;
}

/** The columns of a relationship's end as declared: one, or a composite key's in order, separated
 *  by commas (the server's key_list, REQ-1586). */
export function keyColumns(stored: string): string[] {
  return stored
    .split(",")
    .map((k) => k.trim())
    .filter((k) => k !== "");
}

/** The column of an end that takes one, a function's or a code resolver's: a composite key's
 *  columns are none of them it. */
export function oneColumn(stored: string): string {
  return keyColumns(stored).length > 1 ? "" : stored;
}

/** How many columns each end of a relationship names. */
export type UnpairedKeys = { source: number; target: number };

/** The two ends' lengths when a form joins two tables by keys that do not pair: the columns pair
 *  in order, so each end names as many as the other. Null when they pair, when an end is not
 *  picked yet, and through a junction, where each end pairs with its own junction key
 *  (REQ-1586). */
export function unpairedKeys(
  form: Pick<RelForm, "targetType" | "sourceColumn" | "targetColumn" | "viaTable">,
): UnpairedKeys | null {
  if (form.targetType !== "table" || form.viaTable) return null;
  const source = keyColumns(form.sourceColumn).length;
  const target = keyColumns(form.targetColumn).length;
  return source > 0 && target > 0 && source !== target ? { source, target } : null;
}

export interface Candidate {
  id: number;
  source_table_id: number;
  target_table_id: number;
  source_column: string;
  target_column: string;
  cardinality: string;
  confidence: number;
  reasoning: string;
  suggested_name?: string;
  /** Where it came from: a run's suggestions are `run:<id>`. */
  scope?: string | null;
  /** One of its tables requires a parameter, so it is never read: no values were compared. */
  reduced_information?: boolean;
}

/** The name a suggestion's relationship takes when accepted: the one suggested, else one made from
 *  the columns it joins: what a decision table's Apply sends with an accepted proposal. */
export function candidateName(c: Candidate, tableNameById: Record<string, string>): string {
  const srcTable = tableNameById[c.source_table_id] ?? String(c.source_table_id);
  const tgtTable = tableNameById[c.target_table_id] ?? String(c.target_table_id);
  return c.suggested_name || `${srcTable}-${c.source_column}-to-${tgtTable}`;
}

/** REQ-826: the sized types given for key columns that declare none, by table (tableRef), then
 *  column. */
export type KeySizes = Record<string, Record<string, string>>;

export const EMPTY_FORM = {
  id: "",
  originalId: "",
  sourceDomain: "",
  sourceTableId: "",
  sourceColumn: "",
  targetType: "table" as "table" | "function" | "resolver",
  targetDomain: "",
  targetTableId: "",
  targetColumn: "",
  targetFunctionName: "",
  functionArg: "",
  cardinality: "many-to-one",
  materialize: false,
  refreshInterval: "300",
  alias: "",
  graphqlAlias: "",
  disableCypher: false,
  sameEntity: false,
  // REQ-2371: the kind a steward picked, which confirms it; "" while none is picked, so the save
  // states none and the suggested (or stored) kind stands.
  relationKind: "" as "" | RelationKind,
  // REQ-1586: junction declaration; blank viaTable means an ordinary FK/PK-backed edge.
  // junctionDeclared is the checkbox state only — it holds the mapping panel open between checking
  // the box and picking a table, after which viaTable is what is stored and what is read back.
  junctionDeclared: false,
  viaTable: "",
  viaSourceColumn: "",
  viaTargetColumn: "",
  viaTypeColumn: "",
  viaTypeValue: "",
  viaLabelSource: "",
  keySizes: {} as KeySizes,
  // REQ-2099: the target's parameters this edge feeds, each from a source column.
  parameters: [] as RelationshipParameter[],
  // REQ-2249: a code resolver relating the two tables, and its columns carrying each one's key.
  resolver: "",
  sourceMatch: "",
  targetMatch: "",
  // REQ-2249: its landed matches kept by the resolver's @change function, rebuilt whole every
  // rebuildEvery seconds ("" = not given).
  incremental: false,
  rebuildEvery: "",
};

export type RelForm = typeof EMPTY_FORM;

/** REQ-2371: a relationship kind as the page names it. */
const KIND_LABEL_KEYS: Record<RelationKind, string> = {
  identity: "relationshipRow.relationKindIdentity",
  lookup: "relationshipRow.relationKindLookup",
  hierarchical: "relationshipRow.relationKindHierarchical",
  related: "relationshipRow.relationKindRelated",
};

/** A generated relationship carries no kind. */
export function kindLabel(t: TFunction, kind: RelationKind | null): string {
  return kind === null ? t("relationshipRow.none") : t(KIND_LABEL_KEYS[kind]);
}

/** REQ-2371: a relationship's kind as its detail reads it, marked suggested until confirmed. */
export function kindReading(t: TFunction, r: Relationship): string {
  return r.relationKindConfirmed
    ? kindLabel(t, r.relationKind)
    : t("relationshipRow.relationKindSuggested", { kind: kindLabel(t, r.relationKind) });
}

/** What a relationship points at, as the list and the detail both show it. */
export function relationshipTargetLabel(
  r: Relationship,
  tableDomainById: Record<string, string>,
  domainsEnabled: boolean,
): string {
  if (r.targetFunctionName) return `fn:${r.targetFunctionName}(${r.functionArg ?? ""})`;
  const tDomain = domainsEnabled ? tableDomainById[r.targetTableId!] : undefined;
  const sDomain = domainsEnabled ? domainToSqlName(r.sourceDomainId ?? "") : undefined;
  return tDomain && tDomain !== sDomain
    ? `${tDomain}.${r.targetTableName}.${r.targetColumn}`
    : `${r.targetTableName}.${r.targetColumn}`;
}

/** REQ-2249: whether a command has a code resolver's shape: a code @query taking exactly two
 * tables and returning columns. The server checks it again, with the keys, on save. */
export function isCodeResolver(f: {
  implKind?: string;
  kind: string;
  arguments: { argKind?: string }[];
  outputColumns?: unknown[] | null;
}): boolean {
  return (
    f.implKind === "code_command" &&
    f.kind === "query" &&
    f.arguments.length === 2 &&
    f.arguments.every((a) => a.argKind === "table_ref") &&
    (f.outputColumns?.length ?? 0) > 0
  );
}

/** REQ-1586 (amended 2026-11-22): the short code a relationship's model type is shown as, which
 * the Rel type columns sort and filter on. */
export const SHAPE_CODE: Record<RelationshipShape, "fk" | "jct" | "dim"> = {
  direct: "fk",
  junction: "jct",
  shared_dimension: "dim",
};

/** Every text a relationship's row shows, which the page's filter searches: kept beside the row
 * that draws them, so a column added to one is added to the other. */
export function relationshipRowTexts(
  r: Relationship,
  t: TFunction,
  tableDomainById: Record<string, string>,
  domainsEnabled: boolean,
): string[] {
  return [
    String(r.id),
    domainsEnabled ? (r.sourceDomainId ?? "") : "",
    r.autoSuggested ? t("relationshipRow.fkBadge") : "",
    r.generated ? t("relationshipRow.generatedBadge") : "",
    r.properties.length > 0 ? t("relShape.prop") : "",
    `${r.sourceTableName}.${r.sourceColumn}`,
    relationshipTargetLabel(r, tableDomainById, domainsEnabled),
    SHAPE_CODE[r.shape],
    kindReading(t, r),
    r.graphqlAlias ?? "",
    (r.viaTableName ? r.cypherType : (r.alias ?? r.computedCypherAlias)) ?? "",
    r.cardinality,
    r.materialize ? t("relationshipRow.yes") : t("relationshipRow.no"),
    r.materialize ? String(r.refreshInterval) : "",
  ];
}

/** REQ-2141: two tables to declare the same entity, each end by its key (a term's Unlinked tables
 * finding names them so). */
export interface SameEntityEnds {
  source_table_id: number;
  source_column: string;
  target_table_id: number;
  target_column: string;
}

/** The parameters of a link to + Relationship filled to declare two tables the same entity:
 * ``add=same-entity`` and each end's table id and key columns. */
export const SAME_ENTITY_ADD_PARAMS = [
  "add",
  "source",
  "sourceColumn",
  "target",
  "targetColumn",
] as const;

/** The link that opens + Relationship filled to declare ``ends`` the same entity. */
export function sameEntityAddHref(ends: SameEntityEnds): string {
  const params = new URLSearchParams({
    add: "same-entity",
    source: String(ends.source_table_id),
    sourceColumn: ends.source_column,
    target: String(ends.target_table_id),
    targetColumn: ends.target_column,
  });
  return `/relationships?${params.toString()}`;
}

/** The create form a :func:`sameEntityAddHref` link fills: its tables and key columns, one to one,
 * same entity checked. Null when the URL names no such form. */
export function sameEntityFormOf(
  params: URLSearchParams,
  tables: Pick<RegisteredTable, "id" | "alias" | "tableName" | "domainId">[],
): RelForm | null {
  if (params.get("add") !== "same-entity") return null;
  const named = (key: (typeof SAME_ENTITY_ADD_PARAMS)[number]): string => {
    const value = params.get(key);
    if (value === null) throw new Error(`the same-entity link names no ${key}`);
    return value;
  };
  const table = (key: "source" | "target") => {
    const id = named(key);
    const found = tables.find((tbl) => String(tbl.id) === id);
    if (!found) throw new Error(`the same-entity link names table ${id}, which is not registered`);
    return found;
  };
  const source = table("source");
  const target = table("target");
  return {
    ...EMPTY_FORM,
    sourceDomain: domainToSqlName(source.domainId),
    sourceTableId: tableRef(source),
    sourceColumn: named("sourceColumn"),
    targetDomain: domainToSqlName(target.domainId),
    targetTableId: tableRef(target),
    targetColumn: named("targetColumn"),
    cardinality: "one-to-one",
    sameEntity: true,
  };
}
