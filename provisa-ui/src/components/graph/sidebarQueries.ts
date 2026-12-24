// Copyright (c) 2026 Kenneth Stott
// Canary: 1b70197f-f805-443a-ace8-5fced2fc27bb
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2376 (amended 2026-12-03, GENERATED QUERIES HAVE NO WILDCARDS): the queries the Graph page's
// sidebar chips run name every label and relationship type they reach. The * chips and a property
// key's chip are expanded, when they are generated, to the labels and relationship types the view
// draws (the Domains picker's selection), one MATCH per label or relationship, unioned: a node of
// no label or a hop of no type reaches only what the domain filter selects at run time, so the same
// query would answer differently under another filter.

import { compoundLabelOf } from "./dropPath";
import type { SchemaNodeLabel, SchemaRel } from "./graph-schema-types";

/** The rows each chip's MATCH reads. */
const LIMIT = 25;

const UNION = "\nUNION ALL\n";

/** The labels of ``labels`` whose table takes arguments to read (a native filter): no chip reads
 * them without the arguments, so no expansion names them. */
export function parameterizedLabels(labels: readonly SchemaNodeLabel[]): ReadonlySet<string> {
  return new Set(labels.filter((n) => n.nativeFilterColumns.length > 0).map(compoundLabelOf));
}

/** The labels a chip may read, each as a query writes it, sorted. */
function readable(labels: readonly SchemaNodeLabel[]): SchemaNodeLabel[] {
  return labels
    .filter((n) => n.nativeFilterColumns.length === 0)
    .sort((a, b) => compoundLabelOf(a).localeCompare(compoundLabelOf(b)));
}

/** Each relationship of ``rels`` (of ``type`` alone, when given) once by its ends and type, both
 * ends readable without arguments, in a stable order. */
function relEnds(
  rels: readonly SchemaRel[],
  parameterized: ReadonlySet<string>,
  type?: string,
): SchemaRel[] {
  const seen = new Map<string, SchemaRel>();
  for (const r of rels) {
    if (type !== undefined && r.type !== type) continue;
    if (parameterized.has(r.source) || parameterized.has(r.target)) continue;
    const key = `${r.source} ${r.type} ${r.target}`;
    if (!seen.has(key)) seen.set(key, r);
  }
  return [...seen.entries()].sort(([a], [b]) => a.localeCompare(b)).map(([, r]) => r);
}

/** The * label chip: every label the view draws, each its own MATCH. Null when the view draws
 * none a chip may read. */
export function allNodesQuery(labels: readonly SchemaNodeLabel[]): string | null {
  const named = readable(labels);
  if (named.length === 0) return null;
  return named.map((n) => `MATCH (n:${compoundLabelOf(n)}) RETURN n LIMIT ${LIMIT}`).join(UNION);
}

/** The * relationship chip: every relationship the view draws, by its type and its ends' labels,
 * each its own MATCH. Null when none joins two labels a chip may read. */
export function allRelsQuery(
  labels: readonly SchemaNodeLabel[],
  rels: readonly SchemaRel[],
): string | null {
  const ends = relEnds(rels, parameterizedLabels(labels));
  if (ends.length === 0) return null;
  return ends
    .map((r) => `MATCH p=(:${r.source})-[:${r.type}]->(:${r.target}) RETURN p LIMIT ${LIMIT}`)
    .join(UNION);
}

/** A relationship type's chip: its relationships with the ends each joins, named by their labels
 * and returned with the relationship (REQ-2376), each pair of end labels its own MATCH. Null when
 * none of them joins two labels a chip may read. */
export function relTypeQuery(
  type: string,
  labels: readonly SchemaNodeLabel[],
  rels: readonly SchemaRel[],
): string | null {
  const ends = relEnds(rels, parameterizedLabels(labels), type);
  if (ends.length === 0) return null;
  return ends
    .map(
      (r) => `MATCH (a:${r.source})-[r:${r.type}]->(b:${r.target}) RETURN a, r, b LIMIT ${LIMIT}`,
    )
    .join(UNION);
}

/** A type name as a query writes it: in backticks where it is not a plain name, since a session's
 * types are named as their statement named them. */
function typeName(type: string): string {
  return /^[A-Za-z_][A-Za-z0-9_]*$/.test(type) ? type : `\`${type.replaceAll("`", "``")}\``;
}

/** A session relationship type's pill (REQ-2176): its relationships with both ends, whatever the
 * ends are -- the session's nodes, which may carry no label a pattern could name, or model rows.
 * A session's relationships are reached under any domain filter; the model's rows of a type both
 * hold are those of the selected domains, as the sidebar draws them. A type the model holds too (``rels``: the model's, of every domain) is read as
 * two branches, the model's relationships and the session's, so neither fills the other's rows.
 * Both branches leave the ends open: a union's branches answer the same columns. */
export function sessionRelTypeQuery(type: string, rels: readonly SchemaRel[]): string {
  const match = `MATCH (a)-[r:${typeName(type)}]->(b)`;
  const answer = `RETURN a, r, b LIMIT ${LIMIT}`;
  const ends = relEnds(rels, new Set(), type);
  if (ends.length === 0) return `${match} ${answer}`;
  const ofModel = ends.map((r) => `(a:${r.source} AND b:${r.target})`).join(" OR ");
  return [`(${ofModel})`, `NOT (${ofModel})`]
    .map((where) => `${match} WHERE ${where} ${answer}`)
    .join(UNION);
}

/** A property key's chip: the key's values on each label and each relationship the view draws that
 * holds it, each its own MATCH. Null when no label or relationship a chip may read holds it. */
export function propertyKeyQuery(
  key: string,
  labels: readonly SchemaNodeLabel[],
  rels: readonly SchemaRel[],
): string | null {
  const nodes = readable(labels)
    .filter((n) => n.properties.includes(key))
    .map(
      (n) =>
        `MATCH (n:${compoundLabelOf(n)})\nWHERE n.${key} IS NOT NULL\n` +
        `RETURN DISTINCT "node" AS entity, n.${key} AS ${key}\nLIMIT ${LIMIT}`,
    );
  const edges = relEnds(rels, parameterizedLabels(labels))
    .filter((r) => r.properties.includes(key))
    .map(
      (r) =>
        `MATCH (:${r.source})-[r:${r.type}]->(:${r.target})\nWHERE r.${key} IS NOT NULL\n` +
        `RETURN DISTINCT "relationship" AS entity, r.${key} AS ${key}\nLIMIT ${LIMIT}`,
    );
  const branches = [...nodes, ...edges];
  return branches.length === 0 ? null : branches.join(UNION);
}

/** What each chip of the sidebar runs, for the labels and relationships it lists: the * chips',
 * each relationship type's and each property key's of ``keys`` (null: the chip runs nothing). */
export interface ChipQueries {
  allNodes: string | null;
  allRels: string | null;
  types: ReadonlyMap<string, string | null>;
  keys: ReadonlyMap<string, string | null>;
}

export function chipQueries(
  labels: readonly SchemaNodeLabel[],
  rels: readonly SchemaRel[],
  keys: readonly string[],
): ChipQueries {
  return {
    allNodes: allNodesQuery(labels),
    allRels: allRelsQuery(labels, rels),
    types: new Map(rels.map((r) => [r.type, relTypeQuery(r.type, labels, rels)])),
    keys: new Map(keys.map((k) => [k, propertyKeyQuery(k, labels, rels)])),
  };
}
